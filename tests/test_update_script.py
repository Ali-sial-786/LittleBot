"""scripts/update.py: LittleBot gets the new version, and the one from before comes back when it doesn't work.

A small robot in a temporary folder: a git "GitHub", a clone of it, and stand-ins for LittleBot, the installer and
systemctl that do what files in the version say (so a bad version is bad, and going back makes it good again)."""

from __future__ import annotations

import importlib.util
import json
import os
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[1]
pytestmark = pytest.mark.skipif(shutil.which("git") is None or os.name == "nt", reason="needs git and a POSIX shell")

PYTHON = """#!/bin/sh
echo "python $*" >> "$ROBOT/../calls"
case "$*" in
  *load_config*) exit "$(cat settings_ok)" ;;
  *"-m littlebot"*)
    if [ "$(cat trial_ok)" = 3 ]; then
      echo "LittleBot: parts that didn't start: $(cat parts)" >&2; echo "free(): bad luck at exit" >&2
    else
      echo "RuntimeError: no face" >&2
    fi
    exit "$(cat trial_ok)" ;;
esac
"""
SYSTEMCTL = """#!/bin/sh
state="$ROBOT/../state"
case "$*" in
  *" start "*) echo "start $(cat "$ROBOT/version")" >> "$ROBOT/../calls"; cat "$ROBOT/runs" > "$state" ;;
  *" stop "*) echo stop >> "$ROBOT/../calls"; echo inactive > "$state" ;;
  *" reset-failed "*) echo reset-failed >> "$ROBOT/../calls" ;;
  *" show "*) case "$(cat "$state")" in
      good) printf 'ActiveState=active\\nMainPID=7\\nStatusText=LittleBot is running\\nNotifyAccess=main\\n' ;;
      silent) printf 'ActiveState=active\\nMainPID=7\\nStatusText=\\nNotifyAccess=main\\n' ;;
      *) printf 'ActiveState=%s\\nMainPID=0\\nStatusText=\\nNotifyAccess=main\\n' "$(cat "$state")" ;;
    esac ;;
esac
"""
INSTALL = """echo "install $(cat version) $*" >> ../calls
echo "==> Python environment"; echo "Requirement already satisfied: numpy"; echo "WARNING: no autologin"
if [ -f ../wait ]; then touch ../waiting; while [ -f ../wait ]; do sleep 0.02; done; fi
echo "installed $(cat version)"
exit "$(cat install_ok)"
"""


@pytest.fixture
def robot(tmp_path, monkeypatch):
    spec = importlib.util.spec_from_file_location("update_script", ROOT / "scripts" / "update.py")
    assert spec and spec.loader
    script: Any = importlib.util.module_from_spec(spec)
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
    (maker / "scripts" / "backup.py").write_text("")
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

    def until_the_installer() -> subprocess.Popen[str]:
        """The update as a program of its own, stopped in the middle: the new files are there, the installer runs."""
        (tmp_path / "wait").touch()
        p = subprocess.Popen([sys.executable, str(ROOT / "scripts" / "update.py")], stdout=subprocess.PIPE,
                             stderr=subprocess.STDOUT, text=True, start_new_session=True,
                             # (tests may run where Ctrl-C is ignored: behind a "&")
                             preexec_fn=lambda: signal.signal(signal.SIGINT, signal.SIG_DFL), env={
                                 **os.environ, "LITTLEBOT_REPO": str(here), "LITTLEBOT_UPDATE_START_S": "1.5",
                                 "LITTLEBOT_UPDATE_STEADY_S": "0.3"})
        deadline = time.monotonic() + 20
        while not (tmp_path / "waiting").exists():
            assert p.poll() is None and time.monotonic() < deadline
            time.sleep(0.02)
        return p

    def go_on() -> None:
        (tmp_path / "wait").unlink()
        (tmp_path / "waiting").unlink()

    return SimpleNamespace(update=lambda *a: script.main(list(a)), release=release, first=first, here=here, unit=unit,
                           script=script, until_the_installer=until_the_installer, go_on=go_on,
                           set_state=(tmp_path / "state").write_text, mark=here / "data" / "updating.json",
                           log=lambda: (here / "data" / "logs" / "update.log").read_text(),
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
    assert "backup.py create --why before-update" in calls[0] and calls[1] == "stop"
    assert calls[-2:] == ["reset-failed", "start 2"]  # also after it had ended too often for systemd to start it
    assert not robot.mark.exists() and "LittleBot is updated" in robot.log()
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
    assert robot.state() == "good" and robot.calls()[-1] == "start 1" and not robot.mark.exists()
    if "pyproject.toml" in bad:
        assert robot.calls()[-3] == "install 1 --yes --with-service"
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


# ---------------------------------------------------------------- parts that don't start
def test_a_part_that_no_longer_starts_is_a_reason_to_go_back(robot, capsys):
    robot.release("2", trial_ok="3", parts="dashboard, media")
    assert robot.update() == 1 and robot.head() == robot.first and robot.state() == "good"
    assert "parts of the new version don't start: dashboard, media" in capsys.readouterr().out


def test_a_part_that_did_not_start_before_either_is_none(robot, capsys):
    robot.release("2", trial_ok="3", parts="media")
    assert robot.update() == 1  # (the first version starts whole)
    robot.git("reset", "-q", "--hard", "HEAD", at=robot.here)
    subprocess.run(["git", "-C", str(robot.here), "pull", "-q", "--ff-only"], check=True)
    capsys.readouterr()
    new = robot.release("3")
    assert robot.update() == 0 and robot.head() == new
    assert "(These parts don't start, as before: media)" in capsys.readouterr().out
    robot.release("4", parts="dashboard, media")
    assert robot.update() == 1 and "don't start: dashboard" in capsys.readouterr().out and robot.head() == new
    assert robot.git("worktree", "list", at=robot.here).count("\n") == 0  # nothing left of trying the old one


def test_the_version_from_before_may_not_know_how_to_be_tried(robot, capsys):
    robot.release("1b", trial_ok="2")  # (an older LittleBot: "unrecognized arguments: --trial")
    subprocess.run(["git", "-C", str(robot.here), "pull", "-q", "--ff-only"], check=True)
    new = robot.release("2", trial_ok="3", parts="media")
    assert robot.update() == 0 and robot.head() == new
    assert "(These parts don't start: media)" in capsys.readouterr().out


# ---------------------------------------------------------------- what can come in between
def test_a_full_card_stops_it_before_anything_happens(robot, capsys, monkeypatch):
    robot.release("2")
    monkeypatch.setattr(robot.script.shutil, "disk_usage", lambda _p: SimpleNamespace(free=90_000_000))
    assert robot.update() == 2 and "only 90 MB left" in capsys.readouterr().err
    assert not robot.calls() and robot.head() == robot.first and robot.state() == "good"


def test_littlebot_runs_again_even_when_the_installer_fails_both_ways(robot, capsys):
    """No internet any more, for example: it ran with what was there."""
    old = robot.release("1b", install_ok="1")
    assert robot.update() == 0
    robot.release("2", **{"pyproject.toml": "new"})
    assert robot.update() == 1
    assert "starting the version from before without it" in capsys.readouterr().out
    assert robot.head() == old and robot.state() == "good" and not robot.mark.exists()


def test_only_the_installers_steps_are_shown_unless_it_fails(robot, capsys):
    robot.release("2", **{"pyproject.toml": "new"})
    assert robot.update() == 0
    out = capsys.readouterr().out
    assert "==> Python environment\nWARNING: no autologin\n" in out and "Requirement already" not in out
    assert "Requirement already satisfied: numpy" in robot.log() and "installed 2" in robot.log()
    robot.release("3", **{"pyproject.toml": "newer", "install_ok": "1"})
    assert robot.update() == 1
    out = capsys.readouterr().out
    assert "WARNING: no autologin\ninstalled 3\n" in out and "update.log)" in out  # its last words


def test_an_update_in_deep_sleep_says_that_it_still_sleeps(robot, capsys):
    robot.release("2", scripts__udev__some="rule")
    assert robot.update() == 0 and "deep sleep" not in capsys.readouterr().out
    assert any(c.startswith("install 2") for c in robot.calls())  # (a rule for udev is the installer's to put in place)
    (robot.here / "data" / "deep_sleep.json").write_text("{}")
    robot.release("3")
    assert robot.update() == 0 and robot.state() == "good"
    assert "still in deep sleep: wake it up on the dashboard" in capsys.readouterr().out


def test_a_service_that_gave_up_gets_the_new_version_started(robot):
    robot.set_state("failed")
    robot.release("2")
    assert robot.update() == 0 and robot.state() == "good" and robot.calls()[-1] == "start 2"


def test_the_first_version_that_can_copy_the_settings_does_it(robot):
    subprocess.run(["git", "-C", str(robot.here), "rm", "-q", "scripts/backup.py"], check=True)
    robot.git("commit", "-qm", "from before there were backups", at=robot.here)
    robot.git("branch", "-m", "old", at=robot.here)
    robot.git("branch", "main", "origin/main", at=robot.here)
    new = robot.release("2")
    assert robot.update("--branch", "main") == 0 and robot.head() == new
    calls = robot.calls()
    copy = next(i for i, c in enumerate(calls) if "backup.py create" in c)
    assert calls[0] == "stop" and copy == 1 and "start 2" in calls[copy:]


@pytest.mark.parametrize("next_version", [None, "3"])
def test_a_power_cut_in_the_middle_is_no_dead_end(robot, capsys, next_version):
    new = robot.release("2", **{"pyproject.toml": "new"})
    p = robot.until_the_installer()
    p.kill()
    p.communicate()
    robot.go_on()
    assert robot.head() == new and robot.state() == "inactive" and robot.mark.exists()
    # ... which also left things half written
    (robot.here / "version").write_text("")
    (robot.here / ".git" / "index.lock").touch()
    assert robot.update("--check") == 0
    assert "interrupted" in capsys.readouterr().out and robot.mark.exists()
    if next_version:
        new = robot.release(next_version)
    assert robot.update() == 0
    out = capsys.readouterr().out
    assert f"Putting everything back as it was ({robot.first[:7]})" in out and "is updated" in out
    assert robot.head() == new and robot.state() == "good" and not robot.mark.exists()
    assert (robot.here / "version").read_text() == (next_version or "2")
    assert robot.calls().count("start 1") == 0  # the old one isn't started on the way


def test_a_power_cut_before_anything_is_installed(robot, monkeypatch):
    new = robot.release("2")
    with monkeypatch.context() as m:
        m.setattr(robot.script, "trial", lambda: sys.exit("the power is gone"))
        with pytest.raises(SystemExit):
            robot.update()
    assert robot.mark.exists() and robot.state() == "inactive"
    assert robot.update() == 0 and robot.head() == new and robot.state() == "good" and not robot.mark.exists()


def test_after_a_power_cut_and_nothing_to_go_to_littlebot_runs_as_before(robot, capsys):
    """GitHub has nothing new any more (or can't be reached): what ran before runs again."""
    new = robot.release("2")
    robot.git("fetch", "-q", "origin", at=robot.here)
    robot.git("reset", "-q", "--hard", robot.first)
    # the cut came while git was writing: some new files are there, but git doesn't know them yet
    robot.mark.write_text(json.dumps({"was": robot.first, "was_branch": "main", "was_running": True, "new": new}))
    (robot.here / "version").write_text("2")
    robot.set_state("inactive")
    assert robot.update() == 0
    assert "up to date" in capsys.readouterr().out and robot.state() == "good" and robot.head() == robot.first
    assert (robot.here / "version").read_text() == "1" and not robot.mark.exists()
    robot.mark.write_text(json.dumps({"was": robot.first, "was_branch": "main", "was_running": True, "new": new}))
    robot.set_state("inactive")
    robot.git("remote", "set-url", "origin", str(robot.here / "nowhere"), at=robot.here)
    assert robot.update() == 2 and robot.state() == "good" and not robot.mark.exists()


def test_new_files_git_does_not_know_yet_are_not_in_the_way(robot):
    new = robot.release("2", brand_new="hello")
    robot.git("fetch", "-q", "origin", at=robot.here)
    (robot.here / "brand_new").write_text("hello")  # written by the update that was cut off ...
    (robot.here / "mine").write_text("my own notes")  # ... and one that is nobody's business
    robot.mark.write_text(json.dumps({"was": robot.first, "was_branch": "main", "was_running": False, "new": new}))
    assert robot.update() == 0 and robot.head() == new
    assert (robot.here / "mine").read_text() == "my own notes" and (robot.here / "brand_new").read_text() == "hello"


def test_empty_files_left_in_git_by_a_power_cut(robot):
    new = robot.release("2")
    robot.git("fetch", "-q", "origin", at=robot.here)
    loose = [f for f in (robot.here / ".git" / "objects").glob("??/*")
             if f.name in robot.git("rev-parse", new) or f.parent.name + f.name == new]
    robot.mark.write_text(json.dumps({"was": robot.first, "was_branch": "main", "was_running": True, "new": new}))
    for f in loose:
        f.chmod(0o644)
        f.write_text("")
    (robot.here / ".git" / "refs" / "remotes" / "origin" / "main").write_text("")
    assert robot.update() == 0 and robot.head() == new and robot.state() == "good"


def test_it_goes_on_when_ssh_breaks_off(robot):
    new = robot.release("2", **{"pyproject.toml": "new"})
    p = robot.until_the_installer()
    p.stdout.close()  # the terminal is gone ...
    os.killpg(p.pid, signal.SIGHUP)  # ... and everybody is told so
    robot.go_on()
    assert p.wait(timeout=30) == 0
    assert robot.head() == new and robot.state() == "good" and not robot.mark.exists()
    assert "installed 2" in robot.log() and "LittleBot is updated" in robot.log()


@pytest.mark.parametrize("sig", [signal.SIGTERM, signal.SIGINT])
def test_told_to_stop_in_the_middle_it_goes_back(robot, sig):
    robot.release("2", **{"pyproject.toml": "new"})
    p = robot.until_the_installer()
    p.send_signal(sig)
    time.sleep(0.2)
    robot.go_on()
    out, _ = p.communicate(timeout=30)
    assert p.returncode == 1 and "back on the version from before" in out
    assert robot.head() == robot.first and robot.state() == "good" and robot.calls()[-1] == "start 1"


def test_only_one_at_a_time(robot, capsys):
    new = robot.release("2", **{"pyproject.toml": "new"})
    p = robot.until_the_installer()
    assert robot.update() == 2 and "another update is running" in capsys.readouterr().err
    robot.go_on()
    p.communicate(timeout=30)
    assert p.returncode == 0 and robot.head() == new


def test_the_words_it_goes_by_are_littlebots(robot):
    """What a trial start says and how it ends (littlebot/app/main.py), and what systemd is told (watchdog.py)."""
    from littlebot.app import deep_sleep, main
    from littlebot.core import health, watchdog

    assert (robot.script.NOT_ALL_PARTS, robot.script.PARTS) == (main.NOT_ALL_PARTS, main.PARTS)
    assert f"STATUS={robot.script.RUNNING}\n" in Path(watchdog.__file__).read_text(encoding="utf-8").replace("\\n", "\n")
    assert health.UPDATE_MARK == ROOT / robot.script.MARK
    assert robot.script.DEEP_SLEEP.name == deep_sleep.FILE
    assert main.build_parser().parse_args(["--trial"]).trial
