"""Copies of what only this robot knows, and the way back when something breaks.

A power cut or a worn SD card can damage the database, and a change of settings can go wrong. So LittleBot keeps
copies (zip files in ``data/backups``, only readable by its own user): once a day, before an update
(scripts/update.sh) and when asked (scripts/backup.py, the dashboard). In them: the database (parent settings, the
dashboard's password as a hash, the child's profile, who's who), ``config/local.yaml``, ``config/calibration.yaml``
and what a parent recorded or wrote themselves (``data/sounds``, ``data/activities``). Never in them: API keys and the
ChatGPT sign-in, so a copy can be kept elsewhere; after a restore on a new SD card one signs in again.

Ways back:

* When LittleBot starts and the database is damaged (or gone), it repairs it, or puts it aside and the newest good
  copy takes its place (:func:`heal`). With nothing left it starts as if it were new, instead of not at all.
* By hand: ``scripts/backup.py restore`` (docs/PI_SETUP.md, "Backups").
"""

from __future__ import annotations

import asyncio
import contextlib
import errno
import logging
import os
import re
import shutil
import sqlite3
import tempfile
import time
import zipfile
import zlib
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Iterator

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
EMPTY = "the file is empty"
# SQLITE_IOERR_READ, _SHORT_READ and _CORRUPTFS: a piece of the memory card can't be read any more.
CARD_ERRORS = (sqlite3.SQLITE_IOERR_READ, sqlite3.SQLITE_IOERR_SHORT_READ, sqlite3.SQLITE_IOERR_CORRUPTFS)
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
    for again in (False, True):
        try:
            if not db.exists():
                return None
            if db.stat().st_size == 0:
                return EMPTY
            with contextlib.closing(sqlite3.connect(db, timeout=5.0)) as con:
                found = [str(r[0]) for r in con.execute("PRAGMA quick_check(3)").fetchall()]
            return None if found == ["ok"] else "; ".join(found)[:200] or "unreadable"
        except sqlite3.OperationalError as e:
            if e.sqlite_errorcode not in CARD_ERRORS:  # busy, no permission: not damaged
                log.warning("the database couldn't be checked: %s", e)
                return None
            if again:  # a piece of the card can't be read, and it wasn't just a moment
                return str(e)
            time.sleep(1.0)
        except sqlite3.DatabaseError as e:  # "file is not a database", "disk image is malformed"
            return str(e)
    return None


@dataclass(frozen=True)
class Healed:
    """What :func:`heal` did. ``how``: "repaired" (everything that was in it is still there), "copy" (as it was when
    that copy was made), "part" (what could still be read), "new" (nothing was left: as on the first day) or "stuck"
    (no room to repair it: left as it is)."""

    how: str
    said: str


class _NoRoom(Exception):
    pass


def _full(e: BaseException) -> bool:
    return (isinstance(e, OSError) and e.errno in (errno.ENOSPC, errno.EDQUOT, errno.EROFS)) \
        or getattr(e, "sqlite_errorcode", None) == sqlite3.SQLITE_FULL


def heal(db: Path, folder: Path, now: datetime | None = None) -> Healed | None:
    """Before LittleBot opens its database: a damaged one, or one that is gone, is replaced by the best there is: all
    of it when everything can still be read, else the newest good copy, else what can be read. The damaged one is kept
    beside it. None: nothing was wrong."""
    there, found = copies(folder), damage(db)
    if db.exists():
        if found is None or (found == EMPTY and not there):  # (SQLite makes a new one from an empty file)
            return None
        what = f"the database was damaged ({found})"
    elif there:
        what = "the database was gone"
    else:
        return None
    aside = db.with_name(f"{db.name}.damaged-{(now or datetime.now()):%Y-%m-%d-%H%M%S}")
    try:
        with tempfile.TemporaryDirectory(dir=db.parent) as tmp:  # nothing is moved before the new one is there, whole
            new = Path(tmp) / DB_NAME
            how, does = _best(db, there, new, unreadable=found == EMPTY or not db.exists())
            if new.exists():
                os.chmod(new, 0o600)
                _sync(new)
            for end in ("-wal", "-shm"):  # its log first: it must never be played into another database
                with contextlib.suppress(FileNotFoundError):
                    os.replace(f"{db}{end}", f"{aside}{end}")
            if db.exists():
                if new.exists():
                    with contextlib.suppress(OSError):  # (so there is a database at every moment)
                        os.link(db, aside)
                if not aside.exists():
                    os.replace(db, aside)
                does += f"; the damaged one is kept as {aside.name}"
            if new.exists():
                os.replace(new, db)
            _sync(db.parent)
    except (OSError, _NoRoom) as e:
        how, does = "stuck", (f"it could not be repaired ({e}): LittleBot needs a little free space on the memory card, "
                              "and a card that can still be written to")
    log.error("backup: %s; %s", what, does)
    return Healed(how, f"{what}; {does}")


def _best(db: Path, there: list[Copy], to: Path, *, unreadable: bool) -> tuple[str, str]:
    """Put the best there is at ``to``: how good that is, and what was done, in words. Raises _NoRoom."""
    if not unreadable and _salvage(db, to):
        return "repaired", "everything in it could still be read, and is in a new one"
    for c in there:
        try:
            with zipfile.ZipFile(c.path) as z, z.open(DB_NAME) as src, open(to, "wb") as dst:
                shutil.copyfileobj(src, dst)
            if to.stat().st_size == 0 or damage(to) is not None:
                raise BackupError("the copy is damaged too")
            return "copy", f"the copy from {c.at:%Y-%m-%d %H:%M} took its place"
        except (OSError, KeyError, zipfile.BadZipFile, zlib.error, BackupError) as e:
            _gone(to)
            if _full(e):
                raise _NoRoom(e) from e
            log.warning("backup: %s can't be used: %s", c.path.name, e)
    if not unreadable and (kept := _rescue(db, to)):
        return "part", f"there is no copy of it, but {kept} entries could still be read and were kept"
    _gone(to)
    return "new", "there is no copy of it: LittleBot starts as new"


def _gone(db: Path) -> None:
    for end in ("", "-wal", "-shm", "-journal"):
        with contextlib.suppress(FileNotFoundError):
            os.unlink(f"{db}{end}")


def _salvage(db: Path, to: Path) -> bool:
    """All of a database that is damaged only in how it is kept, as a new one at ``to``. False: something is lost."""
    try:
        with contextlib.closing(sqlite3.connect(db, timeout=5.0, isolation_level=None)) as con:
            con.execute("VACUUM INTO ?", (str(to),))
        with contextlib.closing(sqlite3.connect(to, isolation_level=None)) as con:
            con.execute("REINDEX")
            if [r[0] for r in con.execute("PRAGMA integrity_check(1)")] == ["ok"]:
                return True
    except (OSError, sqlite3.Error) as e:
        if _full(e):
            _gone(to)
            raise _NoRoom(e) from e
        log.info("backup: not everything in the database can be read any more (%s)", e)
    _gone(to)
    return False


def _rescue(db: Path, to: Path) -> int:
    """What can still be read of a damaged database, row by row from both ends of every table, as a new one at
    ``to``. How many rows that is."""
    kept = 0
    try:
        with contextlib.closing(sqlite3.connect(db, timeout=5.0, isolation_level=None)) as src, \
                contextlib.closing(sqlite3.connect(to, isolation_level=None)) as dst:
            parts = src.execute("SELECT type, name, sql FROM sqlite_master WHERE sql IS NOT NULL AND name NOT LIKE "
                                "'sqlite_%' ORDER BY type = 'table' DESC").fetchall()
            for kind, name, sql in parts:
                with contextlib.suppress(sqlite3.DatabaseError):
                    dst.execute(sql)
                if kind != "table":
                    continue
                quoted = '"' + str(name).replace('"', '""') + '"'
                for way in ("ASC", "DESC"):  # up to the damaged piece, and from the other end back to it
                    with contextlib.suppress(sqlite3.DatabaseError):
                        for row in src.execute(f"SELECT rowid, * FROM {quoted} ORDER BY rowid {way}"):
                            marks = ", ".join("?" * (len(row) - 1))
                            kept += dst.execute(f"INSERT OR IGNORE INTO {quoted} VALUES ({marks})", row[1:]).rowcount
        return kept if damage(to) is None else 0
    except (OSError, sqlite3.Error) as e:
        if _full(e):
            _gone(to)
            raise _NoRoom(e) from e
        log.info("backup: nothing in the database can be read any more (%s)", e)
        return 0


def _sync(path: Path) -> None:
    """On the card, not only in memory."""
    with contextlib.suppress(OSError):
        f = os.open(path, os.O_RDONLY)
        try:
            os.fsync(f)
        finally:
            os.close(f)


# ------------------------------------------------------------------ making one
def _own_files(data_dir: Path, config_dir: Path) -> Iterator[tuple[Path, str]]:
    for name in CONFIG_FILES:
        if (config_dir / name).is_file():
            yield config_dir / name, f"config/{name}"
    for folder in DATA_FOLDERS:
        files, size = [p for p in sorted((data_dir / folder).rglob("*")) if p.is_file() and not p.is_symlink()], 0
        for p in files:
            with contextlib.suppress(OSError):  # gone meanwhile
                size += p.stat().st_size
        if size > FOLDER_LIMIT_BYTES:
            log.warning("backup: data/%s is left out (more than %d MB)", folder, FOLDER_LIMIT_BYTES // 1_000_000)
            continue
        for p in files:
            yield p, f"data/{p.relative_to(data_dir).as_posix()}"


def _add(z: zipfile.ZipFile, path: Path, arc: str) -> None:
    """One of a parent's own files: a strange one is left out, the copy is made all the same."""
    try:
        info = zipfile.ZipInfo.from_file(path, arc, strict_timestamps=False)  # (files from 1970, a clock never set)
        z.writestr(info, path.read_bytes(), zipfile.ZIP_DEFLATED)
    except (OSError, ValueError) as e:  # can't be read; a name that is no text (UnicodeError is a ValueError)
        log.warning("backup: %r is left out (%s)", arc, e)


def make(data_dir: Path, *, why: str = DAILY, config_dir: Path | None = None, keep: int = 7,
         now: datetime | None = None, spare: Path | None = None) -> Copy:
    """Make a copy (also while LittleBot runs) and let the oldest ones of its kind go, but never ``spare``. Raises
    BackupError."""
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
                for path, arc in _own_files(data_dir, Path(config_dir or CONFIG_DIR)):
                    _add(z, path, arc)
            os.chmod(part, 0o600)
            _sync(part)  # on the card before the old ones go
            os.replace(part, folder / name)
            _sync(folder)
            made = Copy(folder / name, now, why, (folder / name).stat().st_size)
    except (OSError, ValueError, sqlite3.Error, zipfile.BadZipFile) as e:
        raise BackupError(f"{type(e).__name__}: {e}") from e
    tidy(folder, keep, made, spare)
    return made


def tidy(folder: Path, keep: int, made: Copy, spare: Path | None = None) -> None:
    """Of the kind of copy that was just ``made``, the newest stay: ``keep`` daily ones, KEEP_OTHERS of any other. The
    one just made always stays (a Raspberry Pi's clock is wrong until it has asked the internet for the time)."""
    left = (max(1, keep) if made.why == DAILY else KEEP_OTHERS) - 1
    for c in copies(folder):
        if c.why != made.why or c.path == made.path or (spare is not None and c.path.resolve() == spare.resolve()):
            continue
        left -= 1
        if left < 0:
            with contextlib.suppress(OSError):
                c.path.unlink()


# ------------------------------------------------------------------ taking one back
def restore(path: Path, data_dir: Path, *, config_dir: Path | None = None, database_only: bool = False,
            tell: Callable[[str], None] = log.warning) -> list[str]:
    """Put a copy back (LittleBot must not be running). What was there before is copied first ("before-restore"); when
    that can't be (a damaged database), it is moved to a folder beside the copies, and ``tell`` says so. The files that
    were put back."""
    data_dir, config_dir = Path(data_dir), Path(config_dir or CONFIG_DIR)
    try:
        with zipfile.ZipFile(path) as z:
            wanted = [n for n in z.namelist() if n == DB_NAME or (not database_only and _known(n))]
            if DB_NAME not in wanted or z.testzip() is not None:
                raise BackupError(f"{Path(path).name} isn't a whole LittleBot backup")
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
                try:
                    make(data_dir, why="before-restore", config_dir=config_dir, spare=Path(path))
                except BackupError as e:
                    aside = _set_aside([_place(n, data_dir, config_dir) for n in wanted], data_dir)
                    if aside is not None:
                        tell(f"What was there couldn't be copied ({e}), so it was moved to {aside}")
                for end in ("-wal", "-shm"):  # they belong to the database that goes
                    with contextlib.suppress(FileNotFoundError):
                        os.unlink(f"{data_dir / DB_NAME}{end}")
                for n, to in got.items():
                    dest = _place(n, data_dir, config_dir)
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    shutil.move(str(to), dest)
        return wanted
    except (OSError, zipfile.BadZipFile, zlib.error) as e:
        raise BackupError(f"{type(e).__name__}: {e}") from e


def _set_aside(files: list[Path], data_dir: Path) -> Path | None:
    """Move what is about to be replaced to a folder of its own (all of it or nothing). None: there was nothing."""
    there = [Path(f"{f}{end}") for f in files for end in (("", "-wal", "-shm") if f.name == DB_NAME else ("",))]
    there = [f for f in there if f.exists()]
    if not there:
        return None
    to = folder_of(data_dir) / f"before-restore-{datetime.now():%Y-%m-%d-%H%M%S}"
    to.mkdir(parents=True, mode=0o700)
    moved: list[tuple[Path, Path]] = []
    try:
        for f in there:
            inside = to / (f.relative_to(data_dir) if f.is_relative_to(data_dir) else Path(f.parent.name, f.name))
            inside.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(f), inside)
            moved.append((f, inside))
    except OSError:
        for f, inside in reversed(moved):
            with contextlib.suppress(OSError):
                shutil.move(str(inside), f)
        raise
    return to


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

    def __init__(self, ctx: Any, *, config_dir: Path | None = None) -> None:
        super().__init__()
        self.ctx = ctx
        self.config_dir = config_dir
        self.keep = int(ctx.config.system.backups)
        self.data_dir = Path(ctx.config.data_path)
        self.healed: Healed | None = ctx.extras.get("database_healed")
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
            except Exception as e:  # noqa: BLE001 - whatever it is, a parent has to know that there is no copy
                why_not = str(e) or type(e).__name__
                if self.failed != why_not:
                    log.error("backup: no copy could be made: %s", why_not, exc_info=not isinstance(e, BackupError))
                self.failed = why_not
                raise e if isinstance(e, BackupError) else BackupError(why_not) from e
            self.failed = None
            log.info("backup: %s (%d KB)", c.path.name, c.size // 1024)
            return c

    def status(self) -> dict[str, Any]:
        there = copies(folder_of(self.data_dir))
        return {"possible": self.possible, "keep": self.keep, "copies": [c.as_dict() for c in there],
                "failed": self.failed, "healed": self.healed.said if self.healed else None,
                "healed_how": self.healed.how if self.healed else None}


def create_service(ctx: Any) -> Backups:
    return Backups(ctx)
