#!/usr/bin/env python3
"""Update LittleBot, and go back by itself when the new version doesn't work.

    scripts/update.py                    # get the newest version of the branch LittleBot is on
    scripts/update.py --check            # only show what is new
    scripts/update.py --branch NAME      # change to another branch (and its newest version)

What it does: a backup of the settings (data/backups), the new version from GitHub, new dependencies when they
changed (scripts/install_pi.sh), a trial start without the screen and without any device, and then LittleBot itself:
it must say that it runs, and go on running. If any of that fails, the version from before is put back and started,
and the reason is printed. Your config/local.yaml, .env and data are never touched. Changes you made to LittleBot's
own files stop it before anything happens.
"""
from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path

REPO = Path(os.environ.get("LITTLEBOT_REPO") or Path(__file__).resolve().parent.parent)
PYTHON = REPO / ".venv" / "bin" / "python"
UNIT = "littlebot.service"
RUNNING = "LittleBot is running"  # what LittleBot tells systemd once everything started (littlebot/core/watchdog.py)
START_S = float(os.environ.get("LITTLEBOT_UPDATE_START_S") or 150)  # it has this long to say so (a cold Pi is slow)
STEADY_S = float(os.environ.get("LITTLEBOT_UPDATE_STEADY_S") or 20)  # and must then run on for this long
TRIAL_S = 180  # the trial start may take this long
# The installer runs only when one of these changed.
INSTALL_WHEN = ("pyproject.toml", "scripts/install_pi.sh", "scripts/download_models.py", "scripts/systemd/",
                "scripts/autostart/", "scripts/littlebot.service", "scripts/set_default_speaker.sh")


class Stop(Exception):
    """Something is in the way; the text says what, for people."""


def say(text: str) -> None:
    print(text, flush=True)


def git(*args: str, check: bool = True) -> str:
    r = subprocess.run(["git", "-C", str(REPO), *args], capture_output=True, text=True)
    if check and r.returncode != 0:
        raise Stop((r.stderr or r.stdout).strip() or f"git {args[0]} failed")
    return r.stdout.strip()


@dataclass
class Service:
    """The LittleBot service of this robot, when one is installed."""

    ctl: list[str]
    install: str  # the installer's option for it

    @classmethod
    def find(cls) -> Service | None:
        if shutil.which("systemctl") is None:
            return None
        user = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "systemd" / "user" / UNIT
        if user.exists():
            return cls(["systemctl", "--user"], "--with-service")
        if Path("/etc/systemd/system", UNIT).exists():
            return cls(["sudo", "systemctl"], "--headless-service")
        return None

    def show(self) -> dict[str, str]:
        r = subprocess.run([*self.ctl, "show", UNIT, "-p", "ActiveState,MainPID,StatusText,NotifyAccess"],
                           capture_output=True, text=True)
        return dict(line.split("=", 1) for line in r.stdout.splitlines() if "=" in line)

    def do(self, what: str) -> None:
        subprocess.run([*self.ctl, what, UNIT], check=False)

    def came_up(self) -> str | None:
        """Wait until LittleBot runs and keeps running. None, or what went wrong."""
        deadline, steady_since, pid = time.monotonic() + START_S, None, None
        says = (REPO / "littlebot" / "core" / "watchdog.py").exists()  # an older one doesn't: that it stays up must do
        while True:
            s, now = self.show(), time.monotonic()
            up = s.get("ActiveState") == "active" and (
                not says or s.get("StatusText") == RUNNING or s.get("NotifyAccess") == "none")
            if up and s.get("MainPID") == pid:
                if steady_since is not None and now - steady_since >= STEADY_S:
                    return None
            else:
                steady_since, pid = (now, s.get("MainPID")) if up else (None, None)
            if s.get("ActiveState") == "failed":
                return "it ended again right after starting"
            if now > deadline and not up:
                return f"it didn't get ready within {START_S:.0f} seconds"
            if now > deadline + 3 * STEADY_S:
                return "it keeps ending and starting again"
            time.sleep(0.5)


def install(service: Service | None) -> None:
    cmd = ["bash", str(REPO / "scripts" / "install_pi.sh"), "--yes"] + ([service.install] if service else [])
    say(f"Installing what changed ({' '.join(cmd[1:])}) ...")
    if subprocess.run(cmd, cwd=REPO).returncode != 0:
        raise Stop("the installer failed")


def trial() -> None:
    """The new version starts and stops, with the real settings read but no device, screen or internet used."""
    say("Trying the new version ...")
    env = {k: v for k, v in os.environ.items() if not k.startswith("LITTLEBOT")}
    r = subprocess.run([str(PYTHON), "-c", "from littlebot.core.config import load_config; load_config(mode='pi')"],
                       cwd=REPO, env=env, capture_output=True, text=True, timeout=TRIAL_S)
    if r.returncode != 0:
        raise Stop(f"the new version can't read your settings: {_last(r.stderr)}")
    with tempfile.TemporaryDirectory(prefix="littlebot-trial-") as tmp:
        try:
            r = subprocess.run([str(PYTHON), "-m", "littlebot", "--mode", "offline", "--headless", "--no-dashboard",
                                "--run-for", "4", "--data-dir", tmp], cwd=REPO, env=env, capture_output=True, text=True,
                               timeout=TRIAL_S)
        except subprocess.TimeoutExpired:
            raise Stop("the new version hangs when it starts") from None
    if r.returncode != 0:
        raise Stop(f"the new version doesn't start: {_last(r.stderr or r.stdout)}")


def _last(text: str) -> str:
    lines = [x for x in text.strip().splitlines() if x.strip()]
    return lines[-1].strip()[:300] if lines else "no message"


def update(branch: str | None, *, check: bool, backup: bool) -> int:
    if shutil.which("git") is None or not (REPO / ".git").exists():
        raise Stop(f"{REPO} isn't a git checkout, so there is nothing to update from")
    was, was_branch = git("rev-parse", "HEAD"), git("symbolic-ref", "--short", "-q", "HEAD", check=False)
    branch = branch or was_branch
    if not branch:
        raise Stop("LittleBot isn't on a branch. Say which one: scripts/update.py --branch main")
    changed = git("status", "--porcelain", "--untracked-files=no")
    if changed and not check:
        raise Stop("some of LittleBot's own files were changed on this robot:\n" + changed +
                   "\nKeep a copy of what you need and undo it (git checkout -- FILE), then update again.")
    say(f"LittleBot is on {was_branch or 'no branch'} at {was[:7]}. Asking GitHub for {branch} ...")
    git("fetch", "origin", branch)
    new = git("rev-parse", "FETCH_HEAD")
    if new == was and branch == was_branch:
        say("LittleBot is up to date.")
        return 0
    news = git("log", "--format=  %h %s", f"{was}..{new}").splitlines()
    say("New:\n" + "\n".join(news[:15]) + (f"\n  ... and {len(news) - 15} more" if len(news) > 15 else ""))
    if check:
        return 0
    files = git("diff", "--name-only", was, new).splitlines()
    needs_install = any(f.startswith(INSTALL_WHEN) for f in files)
    here = git("rev-parse", "-q", "--verify", f"refs/heads/{branch}", check=False)
    base = was if branch == was_branch else here
    if base and subprocess.run(["git", "-C", str(REPO), "merge-base", "--is-ancestor", base, new]).returncode != 0:
        raise Stop(f"the branch {branch} on this robot has commits of its own, so it can't just move on")

    service = Service.find()
    if backup and (REPO / "data" / "littlebot.db").exists():
        if subprocess.run([str(PYTHON), str(REPO / "scripts" / "backup.py"), "create", "--why", "before-update"],
                          cwd=REPO).returncode != 0:
            raise Stop("no backup could be made (--no-backup goes on without one)")
    was_running = service is not None and service.show().get("ActiveState") in ("active", "activating")
    if service and was_running:
        say("Stopping LittleBot ...")
        service.do("stop")
    installed = False
    try:
        if branch != was_branch:
            git("checkout", "-q", *([branch] if here else ["-b", branch, "--track", f"origin/{branch}"]))
        git("merge", "-q", "--ff-only", new)
        if needs_install:
            installed = True
            install(service)
        trial()
        if service and was_running:
            say("Starting LittleBot ...")
            service.do("start")
            wrong = service.came_up()
            if wrong:
                raise Stop(f"the new version doesn't run: {wrong} (journalctl --user-unit littlebot -b | tail -50)")
    except (Stop, subprocess.SubprocessError, OSError, KeyboardInterrupt) as e:
        why = str(e) or type(e).__name__
        say(f"\nThat didn't work: {why}\nGoing back to {was[:7]} ...")
        if service and was_running:
            service.do("stop")
        if branch != was_branch:
            git("checkout", "-q", was_branch or was)
        git("reset", "-q", "--keep", was)
        if installed:
            install(service)
        if service and was_running:
            service.do("start")
            wrong = service.came_up()
            if wrong:
                raise Stop(f"the version from before doesn't start either: {wrong}") from None
        say(f"LittleBot is back on the version from before ({was[:7]}).")
        return 1
    say(f"\nLittleBot is updated: {was[:7]} -> {new[:7]}" + ("." if was_running else ". Start it when you like."))
    return 0


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--check", action="store_true", help="only show what is new")
    p.add_argument("--branch", help="change to this branch")
    p.add_argument("--no-backup", action="store_true", help="don't copy the settings first")
    args = p.parse_args(argv)
    try:
        return update(args.branch, check=args.check, backup=not args.no_backup)
    except Stop as e:
        print(f"Not updated: {e}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
