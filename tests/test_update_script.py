"""scripts/update.py: LittleBot gets the new version, and the one from before comes back when it doesn't work.

A small robot in a temporary folder: a git "GitHub", a clone of it, and stand-ins for LittleBot, the installer and
systemctl that do what files in the version say (so a bad version is bad, and going back makes it good again)."""

from __future__ import annotations

import importlib.util
import os
import shutil
import subprocess
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[1]
pytestmark = pytest.mark.skipif(shutil.which("git") is None or os.name == "nt", reason="needs git and a POSIX shell")

PYTHON = """#!/bin/sh
cd "$ROBOT"
echo "python $*" >> "$ROBOT/../calls"
case "$*" in
  *load_config*) exit "$(cat settings_ok)" ;;
  *"-m littlebot"*) echo "RuntimeError: no face" >&2; exit "$(cat trial_ok)" ;;
esac
"""
SYSTEMCTL = """#!/bin/sh
state="$ROBOT/../state"
case "$*" in
  *" start "*) echo "start $(cat "$ROBOT/version")" >> "$ROBOT/../calls"; cat "$ROBOT/runs" > "$state" ;;
  *" stop "*) echo stop >> "$ROBOT/../calls"; echo inactive > "$state" ;;
  *" show "*) case "$(cat "$state")" in
      good) printf 'ActiveState=active\\nMainPID=7\\nStatusText=LittleBot is running\\nNotifyAccess=main\\n' ;;
      silent) printf 'ActiveState=active\\nMainPID=7\\nStatusText=\\nNotifyAccess=main\\n' ;;
      *) printf 'ActiveState=%s\\nMainPID=0\\nStatusText=\\nNotifyAccess=main\\n' "$(cat "$state")" ;;
    esac ;;
esac
"""
INSTALL = """echo "install $(cat version) $*" >> ../calls; exit "$(cat install_ok)"
"""


@pytest.fixture
def robot(tmp_path, monkeypatch):
    spec = importlib.util.spec_from_file_location("update_script", ROOT / "scripts" / "update.py")
    assert spec and spec.loader
    script: Any = importlib.util.module_from_spec(spec)
    import sys
    monkeypatch.setitem(sys.modules, "update_script", script)  # (its dataclass looks itself up)
    spec.loader.exec_module(script)
    for k, v in {"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.com", "GIT_COMMITTER_NAME": "t",
                 "GIT_COMMITTER_EMAIL": "t@example.com", "GIT_CONFIG_GLOBAL": os.devnull, "HOME": str(tmp_path / "home"),
                 "ROBOT": str(tmp_path / "robot"), "PATH": f"{tmp_path / 'bin'}{os.pathsep}{os.environ['PATH']}"}.items():
        monkeypatch.setenv(k, v)
    monkeypatch.delenv("XDG_CONFIG_HOME", raising=False)
    maker, here = tmp_path / "github", tmp_path / "robot"

    def run(*args: str, at: Path = maker) -> str:
        return subprocess.run(["git", "-C", str(at), *args], check=True, capture_output=True, text=True).stdout.strip()

    def release(version: str, **files: str) -> str:
        for name, text in {"version": version, **files}.items():
            path = maker / name.replace("__", "/")
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text)
        run("add", "-A")
        run("commit", "-qm", f"version {version}")
        return run("rev-parse", "HEAD")

    maker.mkdir()
    run("init", "-q", "-b", "main")
    (maker / "scripts").mkdir()
    (maker / "scripts" / "install_pi.sh").write_text(INSTALL)
    (maker / ".gitignore").write_text(".venv\ndata\nconfig/local.yaml\n")
    (maker / "littlebot" / "core").mkdir(parents=True)
    (maker / "littlebot" / "core" / "watchdog.py").write_text("")
    first = release("1", settings_ok="0", trial_ok="0", install_ok="0", runs="good")
    subprocess.run(["git", "clone", "-q", str(maker), str(here)], check=True, capture_output=True)
    for path, text in ((here / ".venv" / "bin" / "python", PYTHON), (tmp_path / "bin" / "systemctl", SYSTEMCTL)):
        path.parent.mkdir(parents=True)
        path.write_text(text)
        path.chmod(0o755)
    (here / "data").mkdir()
    (here / "data" / "littlebot.db").write_text("settings")
    unit = tmp_path / "home" / ".config" / "systemd" / "user" / "littlebot.service"
    unit.parent.mkdir(parents=True)
    unit.write_text("")
    (tmp_path / "state").write_text("good")
    monkeypatch.setattr(script, "REPO", here)
    monkeypatch.setattr(script, "PYTHON", here / ".venv" / "bin" / "python")
    monkeypatch.setattr(script, "START_S", 1.5)
    monkeypatch.setattr(script, "STEADY_S", 0.3)
    return SimpleNamespace(update=lambda *a: script.main(list(a)), release=release, first=first, here=here, unit=unit,
                           git=run, state=lambda: (tmp_path / "state").read_text().strip(),
                           head=lambda: run("rev-parse", "HEAD", at=here),
                           calls=lambda: (tmp_path / "calls").read_text().splitlines()
                           if (tmp_path / "calls").exists() else [])


def test_nothing_new_changes_nothing(robot, capsys):
    assert robot.update() == 0
    assert "up to date" in capsys.readouterr().out and not robot.calls()


def test_check_only_shows_what_is_new(robot, capsys):
    robot.release("2")
    assert robot.update("--check") == 0
    assert "version 2" in capsys.readouterr().out
    assert robot.head() == robot.first and not robot.calls()


def test_the_new_version_is_tried_and_started_after_a_backup(robot, capsys):
    new = robot.release("2")
    assert robot.update() == 0
    assert robot.head() == new and robot.state() == "good"
    calls = robot.calls()
    assert "backup.py create --why before-update" in calls[0] and calls[1] == "stop" and calls[-1] == "start 2"
    assert not any(c.startswith("install") for c in calls)  # nothing it installs has changed
    assert "is updated" in capsys.readouterr().out


def test_new_dependencies_are_installed_with_the_same_kind_of_service(robot):
    robot.release("2", pyproject__toml="", **{"pyproject.toml": "new"})
    assert robot.update() == 0
    assert "install 2 --yes --with-service" in robot.calls()


@pytest.mark.parametrize("bad, says", [
    ({"trial_ok": "1"}, "doesn't start: RuntimeError: no face"),
    ({"settings_ok": "1"}, "can't read your settings"),
    ({"runs": "failed"}, "ended again right after starting"),
    ({"runs": "silent"}, "didn't get ready"),
    ({"runs": "activating"}, "didn't get ready"),
    ({"install_ok": "1", "pyproject.toml": "new"}, "the installer failed")])
def test_a_version_that_does_not_work_is_taken_back(robot, capsys, bad, says):
    robot.release("2", **bad)
    assert robot.update() == 1
    out = capsys.readouterr().out
    assert says in out and "back on the version from before" in out
    assert robot.head() == robot.first and (robot.here / "version").read_text() == "1"
    assert robot.state() == "good" and robot.calls()[-1] == "start 1"
    if "pyproject.toml" in bad:
        assert robot.calls()[-2] == "install 1 --yes --with-service"
    assert robot.update("--check") == 0  # and the next, better version can be fetched as usual
    better = robot.release("3", settings_ok="0", trial_ok="0", install_ok="0", runs="good")
    assert robot.update() == 0 and robot.head() == better


def test_own_changes_stop_it_before_anything_happens(robot, capsys):
    robot.release("2")
    (robot.here / "version").write_text("mine")
    assert robot.update() == 2
    assert "version" in capsys.readouterr().err and not robot.calls() and robot.head() == robot.first
    robot.git("commit", "-qam", "mine", at=robot.here)
    assert robot.update() == 2 and "commits of its own" in capsys.readouterr().err and not robot.calls()


def test_another_branch_and_back_when_it_fails(robot):
    robot.git("checkout", "-qb", "try/new-ears")
    new = robot.release("2")
    assert robot.update("--branch", "try/new-ears") == 0
    assert robot.head() == new and robot.git("symbolic-ref", "--short", "HEAD", at=robot.here) == "try/new-ears"
    assert robot.update("--branch", "main") == 0 and robot.head() == robot.first
    robot.release("3", trial_ok="1")
    assert robot.update("--branch", "try/new-ears") == 1
    assert robot.head() == robot.first and robot.git("symbolic-ref", "--short", "HEAD", at=robot.here) == "main"


def test_without_a_service_it_is_only_tried(robot, capsys):
    robot.unit.unlink()
    new = robot.release("2")
    assert robot.update() == 0
    assert robot.head() == new and not any(c.startswith(("start", "stop")) for c in robot.calls())
    assert "Start it when you like" in capsys.readouterr().out
