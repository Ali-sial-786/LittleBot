"""Copies of what only this robot knows, and the way back when something breaks.

A power cut or a worn SD card can damage the database, and a change of settings can go wrong. So LittleBot keeps
copies (zip files in ``data/backups``, only readable by its own user): once a day, before an update
(scripts/update.sh) and when asked (scripts/backup.py, the dashboard). In them: the database (parent settings, the
dashboard's password as a hash, the child's profile, who's who), ``config/local.yaml``, ``config/calibration.yaml``
and what a parent recorded or wrote themselves (``data/sounds``, ``data/activities``). Never in them: API keys and the
ChatGPT sign-in, so a copy can be kept elsewhere; after a restore on a new SD card one signs in again.

Ways back:

* When LittleBot starts and the database is damaged, it is put aside and the newest good copy takes its place
  (:func:`heal`). Without a copy LittleBot starts as if it were new, instead of not at all.
* By hand: ``scripts/backup.py restore`` (docs/PI_SETUP.md, "Backups").
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import re
import shutil
import sqlite3
import tempfile
import time
import zipfile
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Iterator

from littlebot.core.paths import CONFIG_DIR
from littlebot.core.service import Service, ServiceStatus

log = logging.getLogger("littlebot.backup")

DB_NAME = "littlebot.db"
CONFIG_FILES = ("local.yaml", "calibration.yaml")
DATA_FOLDERS = ("sounds", "activities")
FOLDER_LIMIT_BYTES = 30_000_000  # a folder of a parent's own files bigger than this is left out (and said so)
DAILY = "daily"
KEEP_OTHERS = 3  # of the copies made before updates, by hand ... this many of each kind are kept
FIRST_S = 300.0  # the first copy is made this long after the start, so it doesn't slow it down
CHECK_EVERY_S = 1800.0
DAY_S = 24 * 3600.0
_NAME = re.compile(r"^littlebot-(\d{4}-\d\d-\d\d-\d{6})(?:-([a-z0-9-]+))?\.zip$")


class BackupError(Exception):
    """A copy could not be made or used; the text says why, for people."""


@dataclass(frozen=True)
class Copy:
    path: Path
    at: datetime
    why: str
    size: int

    def as_dict(self) -> dict[str, Any]:
        return {"name": self.path.name, "at": self.at.astimezone().isoformat(timespec="seconds"), "why": self.why,
                "size": self.size}


def folder_of(data_dir: Path) -> Path:
    return Path(data_dir) / "backups"


def copies(folder: Path) -> list[Copy]:
    """The copies there are, newest first."""
    out = []
    for p in Path(folder).glob("littlebot-*.zip"):
        m = _NAME.match(p.name)
        if m:
            with contextlib.suppress(OSError, ValueError):
                out.append(Copy(p, datetime.strptime(m[1], "%Y-%m-%d-%H%M%S"), m[2] or DAILY, p.stat().st_size))
    return sorted(out, key=lambda c: (c.at, c.path.name), reverse=True)


# ------------------------------------------------------------------ the database
def damage(db: Path) -> str | None:
    """What is wrong with the database file, or None: it is fine (or there is none yet). Only reads."""
    try:
        if not db.exists():
            return None
        if db.stat().st_size == 0:
            return "the file is empty"
        with contextlib.closing(sqlite3.connect(db, timeout=5.0)) as con:
            found = [str(r[0]) for r in con.execute("PRAGMA quick_check(3)").fetchall()]
        return None if found == ["ok"] else "; ".join(found)[:200] or "unreadable"
    except sqlite3.OperationalError as e:  # busy, no permission: not damaged
        log.warning("the database couldn't be checked: %s", e)
        return None
    except sqlite3.DatabaseError as e:  # "file is not a database", "disk image is malformed"
        return str(e)


def heal(db: Path, folder: Path, now: datetime | None = None) -> str | None:
    """Before LittleBot opens its database: a damaged one is put aside and the newest good copy takes its place.
    What was done, in words, or None: nothing was wrong."""
    what = damage(db)
    if what is None or (what == "the file is empty" and not copies(folder)):  # (SQLite makes a new one from that)
        return None
    aside = db.with_name(f"{db.name}.damaged-{(now or datetime.now()):%Y-%m-%d-%H%M%S}")
    for end in ("", "-wal", "-shm"):
        with contextlib.suppress(FileNotFoundError):
            os.replace(f"{db}{end}", f"{aside}{end}")
    for c in copies(folder):
        try:
            with zipfile.ZipFile(c.path) as z, tempfile.TemporaryDirectory(dir=db.parent) as tmp:
                got = Path(tmp) / DB_NAME
                with z.open(DB_NAME) as src, open(got, "wb") as dst:
                    shutil.copyfileobj(src, dst)
                if got.stat().st_size == 0 or damage(got) is not None:
                    raise BackupError("the copy is damaged too")
                os.chmod(got, 0o600)
                os.replace(got, db)
        except (OSError, KeyError, zipfile.BadZipFile, BackupError) as e:
            log.warning("backup: %s can't be used: %s", c.path.name, e)
            continue
        said = (f"the database was damaged ({what}); the copy from {c.at:%Y-%m-%d %H:%M} took its place, the damaged "
                f"one is kept as {aside.name}")
        log.error("backup: %s", said)
        return said
    said = f"the database was damaged ({what}) and there is no copy of it: LittleBot starts as new ({aside.name} is kept)"
    log.error("backup: %s", said)
    return said


# ------------------------------------------------------------------ making one
def _own_files(data_dir: Path, config_dir: Path) -> Iterator[tuple[Path, str]]:
    for name in CONFIG_FILES:
        if (config_dir / name).is_file():
            yield config_dir / name, f"config/{name}"
    for folder in DATA_FOLDERS:
        files = [p for p in sorted((data_dir / folder).rglob("*")) if p.is_file() and not p.is_symlink()]
        if sum(p.stat().st_size for p in files) > FOLDER_LIMIT_BYTES:
            log.warning("backup: data/%s is left out (more than %d MB)", folder, FOLDER_LIMIT_BYTES // 1_000_000)
            continue
        for p in files:
            yield p, f"data/{p.relative_to(data_dir).as_posix()}"


def make(data_dir: Path, *, why: str = DAILY, config_dir: Path = CONFIG_DIR, keep: int = 7,
         now: datetime | None = None) -> Copy:
    """Make a copy (also while LittleBot runs) and let the oldest ones go. Raises BackupError."""
    data_dir, folder = Path(data_dir), folder_of(data_dir)
    db, now = data_dir / DB_NAME, now or datetime.now()
    why = re.sub(r"[^a-z0-9]+", "-", why.lower()).strip("-") or DAILY
    name = f"littlebot-{now:%Y-%m-%d-%H%M%S}" + ("" if why == DAILY else f"-{why}") + ".zip"
    if not db.is_file():
        raise BackupError(f"there is no database to copy ({db})")
    try:
        folder.mkdir(parents=True, exist_ok=True)
        os.chmod(folder, 0o700)
        with tempfile.TemporaryDirectory(dir=folder) as tmp:
            os.chmod(tmp, 0o700)
            still, part = Path(tmp) / DB_NAME, Path(tmp) / name
            with contextlib.closing(sqlite3.connect(db, timeout=10.0)) as src, \
                    contextlib.closing(sqlite3.connect(still)) as dst:
                src.backup(dst)  # consistent also while LittleBot writes
            what = damage(still)
            if what is not None:
                raise BackupError(f"the database is damaged ({what}); the older copies are kept")
            with zipfile.ZipFile(part, "w", zipfile.ZIP_DEFLATED) as z:
                z.write(still, DB_NAME)
                for path, arc in _own_files(data_dir, Path(config_dir)):
                    z.write(path, arc)
            os.chmod(part, 0o600)
            with open(part, "rb") as f:
                os.fsync(f.fileno())  # on the card before the old ones go
            os.replace(part, folder / name)
            made = Copy(folder / name, now, why, (folder / name).stat().st_size)
    except (OSError, sqlite3.Error, zipfile.BadZipFile) as e:
        raise BackupError(f"{type(e).__name__}: {e}") from e
    tidy(folder, keep, made)
    return made


def tidy(folder: Path, keep: int, made: Copy | None = None) -> None:
    """Keep the newest ``keep`` daily copies and KEEP_OTHERS of every other kind, and always the one just ``made``
    (a Raspberry Pi's clock is wrong until it has asked the internet for the time)."""
    seen: dict[str, int] = {made.why: 1} if made is not None else {}
    for c in copies(folder):
        if made is not None and c.path == made.path:
            continue
        seen[c.why] = seen.get(c.why, 0) + 1
        if seen[c.why] > (max(1, keep) if c.why == DAILY else KEEP_OTHERS):
            with contextlib.suppress(OSError):
                c.path.unlink()


# ------------------------------------------------------------------ taking one back
def restore(path: Path, data_dir: Path, *, config_dir: Path = CONFIG_DIR, database_only: bool = False) -> list[str]:
    """Put a copy back (LittleBot must not be running). What was there before is copied first ("before-restore").
    The files that were put back."""
    data_dir, config_dir = Path(data_dir), Path(config_dir)
    try:
        with zipfile.ZipFile(path) as z:
            wanted = [n for n in z.namelist() if n == DB_NAME or (not database_only and _known(n))]
            if DB_NAME not in wanted or z.testzip() is not None:
                raise BackupError(f"{Path(path).name} isn't a whole LittleBot backup")
            with contextlib.suppress(BackupError):  # nothing there yet, or damaged: then there is nothing to keep
                make(data_dir, why="before-restore", config_dir=config_dir)
            data_dir.mkdir(parents=True, exist_ok=True)
            with tempfile.TemporaryDirectory(dir=data_dir) as tmp:
                got = {n: Path(tmp) / f"{i}" for i, n in enumerate(wanted)}
                for n, to in got.items():
                    with z.open(n) as src, open(to, "wb") as dst:
                        shutil.copyfileobj(src, dst)
                    os.chmod(to, 0o600)
                what = damage(got[DB_NAME])
                if what is not None:
                    raise BackupError(f"the database in {Path(path).name} is damaged ({what})")
                for end in ("-wal", "-shm"):  # they belong to the database that goes
                    with contextlib.suppress(FileNotFoundError):
                        os.unlink(f"{data_dir / DB_NAME}{end}")
                for n, to in got.items():
                    dest = _place(n, data_dir, config_dir)
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    shutil.move(str(to), dest)
        return wanted
    except (OSError, zipfile.BadZipFile) as e:
        raise BackupError(f"{type(e).__name__}: {e}") from e


def _known(name: str) -> bool:
    """Only files a backup is made of, whatever a zip file says."""
    parts = name.split("/")
    if any(p in ("", ".", "..") for p in parts) or "\\" in name:
        return False
    if parts[0] == "config":
        return len(parts) == 2 and parts[1] in CONFIG_FILES
    return len(parts) >= 3 and parts[0] == "data" and parts[1] in DATA_FOLDERS


def _place(name: str, data_dir: Path, config_dir: Path) -> Path:
    if name == DB_NAME:
        return data_dir / DB_NAME
    first, rest = name.split("/", 1)
    return (config_dir if first == "config" else data_dir) / rest


# ------------------------------------------------------------------ every day
class Backups(Service):
    """Makes the daily copy while LittleBot runs (``system.backups``: how many are kept, 0: none are made)."""

    name = "backup"

    def __init__(self, ctx: Any, *, config_dir: Path = CONFIG_DIR) -> None:
        super().__init__()
        self.ctx = ctx
        self.config_dir = config_dir
        self.keep = int(ctx.config.system.backups)
        self.data_dir = Path(ctx.config.data_path)
        self.healed: str | None = ctx.extras.get("database_healed")
        self.failed: str | None = None
        self._task: asyncio.Task[None] | None = None
        self._one = asyncio.Lock()

    @property
    def possible(self) -> bool:
        """The database is a file in the data folder (not a test's, not the demo's)."""
        return Path(self.ctx.db.path) == self.data_dir / DB_NAME

    async def start(self) -> None:
        self.set_status(ServiceStatus.RUNNING)
        if self.keep > 0 and self.possible:
            self._task = asyncio.create_task(self._daily())

    async def stop(self) -> None:
        if self._task is not None:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task
            self._task = None
        self.set_status(ServiceStatus.STOPPED)

    async def _daily(self) -> None:
        await asyncio.sleep(FIRST_S)
        while True:
            if self.due():
                with contextlib.suppress(BackupError):
                    await self.make()
            await asyncio.sleep(CHECK_EVERY_S)

    def due(self) -> bool:
        last = next((c for c in copies(folder_of(self.data_dir)) if c.why == DAILY), None)
        return last is None or abs(time.time() - last.at.timestamp()) >= DAY_S

    async def make(self, why: str = DAILY) -> Copy:
        async with self._one:
            try:
                c = await asyncio.to_thread(make, self.data_dir, why=why, config_dir=self.config_dir,
                                            keep=max(1, self.keep))
            except BackupError as e:
                if self.failed != str(e):
                    log.error("backup: no copy could be made: %s", e)
                self.failed = str(e)
                raise
            self.failed = None
            log.info("backup: %s (%d KB)", c.path.name, c.size // 1024)
            return c

    def status(self) -> dict[str, Any]:
        there = copies(folder_of(self.data_dir))
        return {"possible": self.possible, "keep": self.keep, "copies": [c.as_dict() for c in there],
                "failed": self.failed, "healed": self.healed}


def create_service(ctx: Any) -> Backups:
    return Backups(ctx)
