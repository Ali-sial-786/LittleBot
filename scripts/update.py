#!/usr/bin/env python3
"""Update LittleBot, and go back by itself when the new version doesn't work.

    scripts/update.py                    # get the newest version of the branch LittleBot is on
    scripts/update.py --check            # only show what is new
    scripts/update.py --branch NAME      # change to another branch (and its newest version)

A LittleBot that doesn't have this script yet gets it, and the new version, with (docs/PI_SETUP.md):

    git fetch origin main && git show FETCH_HEAD:scripts/update.py > /tmp/update.py
    LITTLEBOT_REPO=$PWD python3 /tmp/update.py --branch main

What it does: a backup of the settings (data/backups), the new version from GitHub, new dependencies when they
changed (scripts/install_pi.sh), a trial start without the screen and without any device, and then LittleBot itself:
it must say that it runs, and go on running. If any of that fails, the version from before is put back and started,
and the reason is printed. Your config/local.yaml, .env and data are never touched. Changes you made to LittleBot's
own files stop it before anything happens.

It goes on when the ssh connection breaks off (what it did is in data/logs/update.log). After a power cut in the
middle of it, run it again: it first puts everything back as it was before.
"""
from __future__ import annotations

import argparse
import collections
import contextlib
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Iterator

REPO = Path(os.environ.get("LITTLEBOT_REPO") or Path(__file__).resolve().parent.parent)
PYTHON = REPO / ".venv" / "bin" / "python"
UNIT = "littlebot.service"
RUNNING = "LittleBot is running"  # what LittleBot tells systemd once everything started (littlebot/core/watchdog.py)
START_S = float(os.environ.get("LITTLEBOT_UPDATE_START_S") or 150)  # it has this long to say so (a cold Pi is slow)
STEADY_S = float(os.environ.get("LITTLEBOT_UPDATE_STEADY_S") or 20)  # and must then run on for this long
TRIAL_S = 180  # the trial start may take this long
NOT_ALL_PARTS, PARTS = 3, "parts that didn't start: "  # littlebot/app/main.py: how a trial start ends then, and says so
ROOM = 500_000_000  # bytes that must be free before anything is changed: the new version, its packages, a backup
MARK = Path("data") / "updating.json"  # there while an update is under way (littlebot/core/health.py looks too)
LOG, LOG_MAX = Path("data") / "logs" / "update.log", 1_000_000
STEPS = ("==>", "WARNING", "ERROR")  # how scripts/install_pi.sh begins the lines worth showing
# The installer runs only when one of these changed.
INSTALL_WHEN = ("pyproject.toml", "scripts/install_pi.sh", "scripts/download_models.py", "scripts/systemd/",
                "scripts/udev/", "scripts/autostart/", "scripts/littlebot.service", "scripts/set_default_speaker.sh")
DEEP_SLEEP = Path("data") / "deep_sleep.json"  # it is there while LittleBot is in deep sleep (littlebot/app/deep_sleep.py)


class Stop(Exception):
    """Something is in the way; the text says what, for people."""


def say(text: str, *, wrong: bool = False, show: bool = True) -> None:
    """To the terminal, while there is one, and to the log. ``show`` False: only to the log."""
    try:
        if show:
            print(text, file=sys.stderr if wrong else sys.stdout, flush=True)
    except (OSError, ValueError):  # ssh broke off
        sys.stdout = sys.stderr = open(os.devnull, "w")  # noqa: SIM115
    with contextlib.suppress(OSError):
        (REPO / LOG).parent.mkdir(parents=True, exist_ok=True)
        with open(REPO / LOG, "a", encoding="utf-8", errors="replace") as f:
            f.write("".join(f"{time.strftime('%Y-%m-%d %H:%M:%S')} {line}\n" for line in text.strip("\n").split("\n")))


def git(*args: str, check: bool = True) -> str:
    """(fsync: what git wrote is on the memory card before anything builds on it.)"""
    r = subprocess.run(["git", "-C", str(REPO), "-c", "core.fsync=all", *args], capture_output=True, text=True,
                       errors="replace")
    if check and r.returncode != 0:
        raise Stop((r.stderr or r.stdout).strip() or f"git {args[0]} failed")
    return r.stdout.strip()


def run(cmd: list[str], *, steps: bool = False) -> int:
    """A command whose words pass through here: it must not end because the terminal is gone. ``steps``: it has a lot
    to say, so only its steps and warnings are shown (and its last words when it fails); the rest is in the log."""
    hidden: collections.deque[str] = collections.deque(maxlen=15)
    p = subprocess.Popen(cmd, cwd=REPO, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                         text=True, errors="replace")
    try:
        assert p.stdout is not None
        for line in p.stdout:
            line = line.rstrip("\n")
            shown = not steps or line.startswith(STEPS)
            say(line, show=shown)
            if shown:
                hidden.clear()
            else:
                hidden.append(line)
        if (code := p.wait()) != 0 and hidden:
            with contextlib.suppress(OSError, ValueError):
                print("\n".join(hidden), flush=True)
        return code
    except BaseException:
        p.terminate()
        p.wait()
        raise


# ---------------------------------------------------------------------- the way back
@dataclass
class Before:
    """How everything was before the update: on the card while it is under way, so that a power cut is no dead end."""

    was: str
    was_branch: str
    was_running: bool
    new: str
    installed: bool = False  # the installer has begun

    def write(self) -> None:
        to = REPO / MARK
        to.parent.mkdir(parents=True, exist_ok=True)
        part = to.with_suffix(".part")
        with open(part, "w", encoding="utf-8") as f:
            json.dump(asdict(self), f)
            f.flush()
            os.fsync(f.fileno())
        os.replace(part, to)
        folder = os.open(to.parent, os.O_RDONLY)
        try:
            os.fsync(folder)
        finally:
            os.close(folder)

    @staticmethod
    def read() -> Before | None:
        """What an update that never came to its end left behind."""
        try:
            return Before(**json.loads((REPO / MARK).read_text(encoding="utf-8")))
        except FileNotFoundError:
            return None
        except (OSError, ValueError, TypeError) as e:
            raise Stop(f"{REPO / MARK} (left by an update that was interrupted) can't be read: {e}") from None

    @staticmethod
    def done() -> None:
        (REPO / MARK).unlink(missing_ok=True)


def mend() -> None:
    """What a git that was cut off leaves behind (nobody else updates now, see alone()): locks, and after a power cut
    files that are empty because they never reached the memory card."""
    at = Path(git("rev-parse", "--absolute-git-dir"))
    for lock in (at / "index.lock", at / "HEAD.lock", *(at / "refs").rglob("*.lock")):
        lock.unlink(missing_ok=True)
    empty = [f for f in (*(at / "objects").glob("??/*"), *(at / "refs").rglob("*"))
             if f.is_file() and not f.stat().st_size]
    for f in empty:
        f.unlink()
    if empty:  # what GitHub sent is asked for again
        for ref in git("for-each-ref", "--format=%(refname)", "refs/remotes/origin", check=False).splitlines():
            git("update-ref", "-d", ref, check=False)
    if subprocess.run(["git", "-C", str(REPO), "status", "--porcelain"], capture_output=True).returncode != 0:
        (at / "index").unlink(missing_ok=True)  # git makes a new one from the version


def files_back(b: Before) -> None:
    """LittleBot's own files as they were before the update. Raises Stop."""
    mend()
    if git("rev-parse", "-q", "--verify", "HEAD", check=False) == "" and b.was_branch:
        git("update-ref", f"refs/heads/{b.was_branch}", b.was)  # the branch's own file was one of the empty ones
    if git("status", "--porcelain", "--untracked-files=no", check=False):
        # They were clean when the update began, so this is what it left half done. (Kept, all the same.)
        git("-c", "user.name=LittleBot", "-c", "user.email=littlebot@localhost", "stash", "push", "-q", "-m",
            "left by an update", check=False)
        git("reset", "-q", "--hard")
    if b.was_branch and git("symbolic-ref", "--short", "-q", "HEAD", check=False) != b.was_branch:
        git("checkout", "-q", "-f", b.was_branch)
    elif not b.was_branch:
        git("checkout", "-q", "-f", "--detach", b.was)
    git("reset", "-q", "--hard", b.was)
    # New files that were written, but not yet noted by git, would be in the way of the next update.
    others = set(git("ls-files", "--others", "--exclude-standard").splitlines())
    if others:
        for line in git("ls-tree", "-r", b.new, check=False).splitlines():
            what, name = line.split("\t", 1)
            if name in others and git("hash-object", "--", str(REPO / name), check=False) == what.split()[2]:
                (REPO / name).unlink(missing_ok=True)


def go_back(b: Before, service: Service | None, *, start: bool = True) -> None:
    """Everything as before the update; LittleBot runs again if it did. Raises Stop when it can't."""
    with ignoring(signal.SIGINT, signal.SIGTERM):  # one thing at a time: this must come to its end
        if service and b.was_running:
            service.do("stop")
        wrong = None
        try:
            files_back(b)
        except (Stop, OSError) as e:
            wrong = f"the files from before couldn't all be put back: {e}"
        if b.installed:
            try:
                install(service)
            except Stop as e:  # (no internet, a full card): it ran with what was there
                say(f"({e}: starting the version from before without it)")
        if service and b.was_running and (start or wrong):
            service.start()
            if (why := service.came_up()) is not None:
                wrong = wrong or f"the version from before doesn't start either: {why}"
        if wrong:
            raise Stop(f"{wrong}\nWhen that is put right (a full memory card, for example), run scripts/update.py "
                       "again.")
        Before.done()


@contextlib.contextmanager
def ignoring(*signals: int) -> Iterator[None]:
    was = {s: signal.signal(s, signal.SIG_IGN) for s in signals}
    try:
        yield
    finally:
        for s, handler in was.items():
            signal.signal(s, handler)


@contextlib.contextmanager
def steady() -> Iterator[None]:
    """Go on when ssh breaks off; end tidily (with the way back) when told to end."""
    def end(_signal: int, _frame: Any) -> None:
        raise KeyboardInterrupt("it was told to stop")

    was = {signal.SIGHUP: signal.signal(signal.SIGHUP, signal.SIG_IGN),
           signal.SIGTERM: signal.signal(signal.SIGTERM, end)}
    try:
        yield
    finally:
        for s, handler in was.items():
            signal.signal(s, handler)


@contextlib.contextmanager
def alone() -> Iterator[None]:
    """Only one update at a time."""
    import fcntl  # noqa: PLC0415 - (not on Windows, where nothing of this is used)

    f = os.open(REPO, os.O_RDONLY)
    try:
        try:
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            raise Stop("another update is running right now") from None
        yield
    finally:
        os.close(f)


# ---------------------------------------------------------------------- the service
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

    def running(self) -> bool:
        """It runs, or is meant to: also when it has just ended too often for systemd to start it again."""
        return self.show().get("ActiveState", "inactive") not in ("inactive", "")

    def do(self, what: str) -> None:
        subprocess.run([*self.ctl, what, UNIT], check=False)

    def start(self) -> None:
        """Also after it failed so often that systemd wouldn't start it any more."""
        subprocess.run([*self.ctl, "reset-failed", UNIT], check=False, capture_output=True)
        self.do("start")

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


# ---------------------------------------------------------------------- the new version
def install(service: Service | None) -> None:
    cmd = ["bash", str(REPO / "scripts" / "install_pi.sh"), "--yes"] + ([service.install] if service else [])
    say(f"Installing what changed ({' '.join(cmd[1:])}) ...")
    if run(cmd, steps=True) != 0:
        raise Stop(f"the installer failed (all it said: {REPO / LOG})")


def trial(where: Path | None = None) -> set[str]:
    """The new version (or the one at ``where``) reads the settings, and starts and stops without any device, screen or
    internet. The parts of it that didn't start."""
    where = where or REPO
    env = {k: v for k, v in os.environ.items() if not k.startswith("LITTLEBOT")}
    r = subprocess.run([str(PYTHON), "-c", "from littlebot.core.config import load_config; load_config(mode='pi')"],
                       cwd=where, env=env, capture_output=True, text=True, timeout=TRIAL_S)
    if r.returncode != 0:
        raise Stop(f"the new version can't read your settings: {_last(r.stderr)}")
    try:
        r = subprocess.run([str(PYTHON), "-m", "littlebot", "--trial"], cwd=where, env=env, capture_output=True,
                           text=True, errors="replace", timeout=TRIAL_S)
    except subprocess.TimeoutExpired:
        raise Stop("the new version hangs when it starts") from None
    if r.returncode == NOT_ALL_PARTS and PARTS in r.stderr:
        return set(r.stderr.rsplit(PARTS, 1)[1].splitlines()[0].strip().split(", "))
    if r.returncode != 0:
        raise Stop(f"the new version doesn't start: {_last(r.stderr or r.stdout)}")
    return set()


def parts_before(was: str) -> set[str] | None:
    """The parts that didn't start in the version from before either. None: it can't tell."""
    with tempfile.TemporaryDirectory(prefix="littlebot-before-") as tmp:
        at = Path(tmp) / "littlebot"
        try:
            git("worktree", "add", "-q", "--detach", str(at), was)
            return trial(at)
        except (Stop, subprocess.SubprocessError):
            return None
        finally:
            git("worktree", "remove", "--force", str(at), check=False)


def copy_settings() -> bool:
    """A backup (littlebot/core/backup.py). False: this version can't make one yet."""
    script = REPO / "scripts" / "backup.py"
    if not script.exists():
        return False
    if run([str(PYTHON), str(script), "create", "--why", "before-update", "--if-any"]) != 0:
        raise Stop("no backup could be made (--no-backup goes on without one)")
    return True


def _last(text: str) -> str:
    lines = [x for x in text.strip().splitlines() if x.strip()]
    return lines[-1].strip()[:300] if lines else "no message"


def update(branch: str | None, *, check: bool, backup: bool) -> int:
    if shutil.which("git") is None or not (REPO / ".git").exists():
        raise Stop(f"{REPO} isn't a git checkout, so there is nothing to update from")
    if not PYTHON.exists():
        raise Stop(f"{PYTHON} isn't there: run scripts/install_pi.sh first")
    service, left = Service.find(), Before.read()
    if left is not None and check:
        say("The last update was interrupted. Run scripts/update.py without --check: it puts everything back first.")
    elif left is not None:
        say(f"The last update was interrupted. Putting everything back as it was ({left.was[:7]}) ...")
        go_back(left, service, start=False)
        try:
            return _update(branch, service, check=False, backup=backup, was_running=left.was_running)
        except BaseException:
            if service and left.was_running and Before.read() is None:  # it ended before anything new began
                service.start()
            raise
    return _update(branch, service, check=check, backup=backup)


def _update(branch: str | None, service: Service | None, *, check: bool, backup: bool,
            was_running: bool = False) -> int:
    """``was_running``: it ran before an earlier update that was interrupted, and is to run in the end."""
    waits = was_running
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
        if waits and service:
            say("Starting LittleBot ...")
            service.start()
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
    if (free := shutil.disk_usage(REPO).free) < ROOM:
        raise Stop(f"there are only {free / 1e6:.0f} MB left on the memory card, and it takes up to {ROOM / 1e6:.0f}. "
                   "Free some space first, for example: sudo apt clean; sudo journalctl --vacuum-size=50M")

    copied = not backup or copy_settings()
    was_running = waits or (service is not None and service.running())
    before = Before(was, was_branch, was_running, new)
    try:
        before.write()
        if service and was_running:
            say("Stopping LittleBot ...")
            service.do("stop")
        if branch != was_branch:
            git("checkout", "-q", *([branch] if here else ["-b", branch, new]))
        git("merge", "-q", "--ff-only", new)
        if needs_install:
            before.installed = True
            before.write()
            install(service)
        if not copied:  # the first version that can; the settings are still as the old one left them
            copy_settings()
        say("Trying the new version ...")
        if broken := trial():
            already = parts_before(was)
            if already is not None and (worse := broken - already):
                raise Stop(f"parts of the new version don't start: {', '.join(sorted(worse))}")
            say(f"(These parts don't start{', as before' if already else ''}: {', '.join(sorted(broken))})")
        if service and was_running:
            say("Starting LittleBot ...")
            service.start()
            wrong = service.came_up()
            if wrong:
                raise Stop(f"the new version doesn't run: {wrong} (journalctl --user-unit littlebot -b | tail -50)")
    except (Stop, subprocess.SubprocessError, OSError, KeyboardInterrupt) as e:
        say(f"\nThat didn't work: {str(e) or 'it was stopped'}\nGoing back to {was[:7]} ...")
        go_back(before, service)
        say(f"LittleBot is back on the version from before ({was[:7]}).")
        return 1
    Before.done()
    say(f"\nLittleBot is updated: {was[:7]} -> {new[:7]}" + ("." if was_running else ". Start it when you like."))
    if (REPO / DEEP_SLEEP).exists():
        say("It is still in deep sleep: wake it up on the dashboard.")
    return 0


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--check", action="store_true", help="only show what is new")
    p.add_argument("--branch", help="change to this branch")
    p.add_argument("--no-backup", action="store_true", help="don't copy the settings first")
    args = p.parse_args(argv)
    with contextlib.suppress(OSError):
        if (REPO / LOG).stat().st_size > LOG_MAX:
            os.replace(REPO / LOG, (REPO / LOG).with_suffix(".old.log"))
    try:
        with alone(), steady():
            return update(args.branch, check=args.check, backup=not args.no_backup)
    except (Stop, OSError) as e:
        say(f"Not updated: {e}", wrong=True)
        return 2
    except KeyboardInterrupt:  # (once anything is changed, this leads back: see _update)
        say("\nStopped. Nothing was changed.", wrong=True)
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
