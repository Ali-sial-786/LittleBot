#!/usr/bin/env python3
"""LittleBot's backups: make one, list them, or put one back.

    .venv/bin/python scripts/backup.py                      # the copies there are
    .venv/bin/python scripts/backup.py create               # make one now (also while LittleBot runs)
    .venv/bin/python scripts/backup.py restore latest       # put the newest one back
    .venv/bin/python scripts/backup.py restore littlebot-2026-12-24-031000.zip
    .venv/bin/python scripts/backup.py restore latest --database-only   # not config/local.yaml ...

LittleBot makes one every day by itself (data/backups, ``system.backups``). In them: the database (settings, the
dashboard's password, profile, who's who), config/local.yaml, config/calibration.yaml, your own sounds and activities;
never API keys or the ChatGPT sign-in. ``restore`` stops LittleBot, first copies what is there now, puts the copy
back and starts LittleBot again.
"""
from __future__ import annotations

import argparse
import shutil
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from littlebot.core import backup  # noqa: E402

SERVICES = (["systemctl", "--user"], ["sudo", "systemctl"])  # scripts/systemd/littlebot.service, the headless one
UNIT = "littlebot.service"
KEEP = 7  # daily copies, when the settings don't say (system.backups)


def _data_dir(given: str | None) -> tuple[Path, int]:
    """Where LittleBot keeps its data, and how many daily copies it keeps there."""
    if given:
        return Path(given).expanduser().resolve(), KEEP
    try:
        from littlebot.core.config import load_config

        cfg = load_config()
        return cfg.data_path, max(1, cfg.system.backups or KEEP)
    except Exception as e:  # noqa: BLE001 - a broken local.yaml is a reason to restore
        why = (str(e).splitlines() or [type(e).__name__])[0]
        print(f"(config/local.yaml can't be read, using {REPO_ROOT / 'data'}: {why})", file=sys.stderr)
        return REPO_ROOT / "data", KEEP


def _running() -> list[str] | None:
    """How to talk to the LittleBot service that runs, or None. One that keeps failing counts too: a damaged database
    may be why, and it is to run again with the one that is put back."""
    if shutil.which("systemctl") is None:
        return None
    for cmd in SERVICES:
        ask = [c for c in cmd if c != "sudo"] + ["show", "-p", "ActiveState", UNIT]
        state = subprocess.run(ask, capture_output=True, text=True).stdout.strip().removeprefix("ActiveState=")
        if state and state != "inactive":
            return cmd
    return None


def _show(copies: list[backup.Copy]) -> None:
    for c in copies:
        print(f"  {c.at:%Y-%m-%d %H:%M}  {c.why:<16} {c.size / 1024:7.0f} KB  {c.path.name}")


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--data-dir", help="where LittleBot keeps its data (default: from the settings)")
    sub = p.add_subparsers(dest="what")
    sub.add_parser("list", help="the copies there are (the default)")
    create = sub.add_parser("create", help="make a copy now")
    create.add_argument("--why", default="by-hand", help="a word for its name (the newest 3 of each are kept)")
    create.add_argument("--if-any", action="store_true", help="no failure when there is nothing to copy yet")
    back = sub.add_parser("restore", help="put a copy back")
    back.add_argument("which", help="'latest', a name from the list, or a path")
    back.add_argument("--database-only", action="store_true", help="leave config/ and your own files as they are")
    back.add_argument("--yes", "-y", action="store_true", help="don't ask")
    args = p.parse_args(argv)
    data, keep = _data_dir(args.data_dir)
    folder = backup.folder_of(data)
    there = backup.copies(folder)

    if args.what in (None, "list"):
        if not there:
            print(f"No backups yet in {folder}.")
            return 0
        print(f"Backups in {folder}, newest first:")
        _show(there)
        return 0

    if args.what == "create":
        if args.if_any and not (data / backup.DB_NAME).exists() and not there:
            print("Nothing to back up yet.")
            return 0
        try:
            c = backup.make(data, why=args.why, keep=keep)
        except backup.BackupError as e:
            print(f"No backup could be made: {e}", file=sys.stderr)
            return 1
        print(f"Made {c.path} ({c.size / 1024:.0f} KB)")
        return 0

    if args.which == "latest":
        if not there:
            print(f"There are no backups in {folder}.", file=sys.stderr)
            return 1
        path = there[0].path
    else:
        path = Path(args.which).expanduser()
        if not path.is_file():
            path = folder / Path(args.which).name
    if not path.is_file():
        print(f"No such backup: {args.which}. The list: scripts/backup.py", file=sys.stderr)
        return 1
    if not args.yes:
        what = "the database" if args.database_only else "the database, config/local.yaml and your own files"
        try:
            sure = input(f"Put {what} back as in {path.name}? What is there now is copied first. [y/N] ")
        except EOFError:
            sure = ""
        if sure.strip().lower() not in ("y", "yes"):
            print("Nothing changed.")
            return 1
    service = _running()
    if service:
        print("Stopping LittleBot ...")
        if subprocess.run([*service, "stop", UNIT]).returncode != 0:
            print("LittleBot could not be stopped: nothing changed.", file=sys.stderr)
            return 1
    try:
        done = backup.restore(path, data, database_only=args.database_only, tell=print)
    except backup.BackupError as e:
        print(f"Nothing was put back: {e}", file=sys.stderr)
        return 1
    finally:
        if service:
            print("Starting LittleBot ...")
            # one that failed too often isn't started again before this
            subprocess.run([*service, "reset-failed", UNIT], capture_output=True)
            subprocess.run([*service, "start", UNIT])
    print(f"Put back from {path.name}: {', '.join(done)}")
    if not service:
        print("Start LittleBot again if you stopped it: systemctl --user start littlebot")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
