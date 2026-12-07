"""Home cameras (littlebot/homecams): an RTSP camera (the garage's Eufy) full screen, with a fake ffplay; the cameras
file and its password; the voice's tools; the screen's row; the dashboard; scripts/setup_camera.py."""

from __future__ import annotations

import asyncio
import importlib.util
import json
import logging
import os
import socket
import stat
import sys
from pathlib import Path
from typing import Any

import pytest

from littlebot.core.arbiter import Resource
from littlebot.core.events import Topics
from littlebot.core.paths import PROJECT_ROOT
from littlebot.homecams.service import SHOWING, STARTED, STOPPED, HomeCamService
from littlebot.nanit.service import NO_STREAM
from littlebot.testing import make_test_context

sys.path.insert(0, str(PROJECT_ROOT / "tests" / "nanit"))
from test_nanit_service import FakeLauncher  # noqa: E402

PASSWORD = "p@ss:w0rd/#1"
GARAGE = {"name": "Garage", "aliases": ["outdoor", "outside"], "url": "rtsp://192.168.2.23/live0",
          "username": "littlebot", "password": PASSWORD}


def write(path: Path, cams: list[dict[str, Any]], mode: int = 0o600) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"cameras": cams}))
    os.chmod(path, mode)


class Env:
    def __init__(self, tmp: Path, cams: list[dict[str, Any]] | None = None, **cfg: Any) -> None:
        self.ctx = make_test_context(homecams=cfg) if cfg else make_test_context()
        self.file = tmp / "cameras.json"
        if cams is not None:
            write(self.file, cams)
        self.launcher = FakeLauncher()
        self.events: list[tuple[str, dict[str, Any]]] = []
        for topic in (STARTED, SHOWING, STOPPED):
            self.ctx.bus.subscribe(topic, lambda e, t=topic: self.events.append((t, dict(e.data or {}))))
        self.svc = HomeCamService(self.ctx, launcher=self.launcher, which=lambda n: f"/usr/bin/{n}", screen=True,
                                  cameras_file=self.file, start_timeout=0.4, retry_every=0.02,
                                  keep_awake_every=0.05)
        self.ctx.homecams = self.svc

    async def until(self, cond: Any, timeout: float = 3.0) -> None:
        end = asyncio.get_running_loop().time() + timeout
        while not cond():
            assert asyncio.get_running_loop().time() < end, "timed out"
            await asyncio.sleep(0.01)


@pytest.fixture
async def env(tmp_path: Path) -> Any:
    e = Env(tmp_path, [GARAGE])
    await e.svc.start()
    yield e
    await e.svc.stop()
    e.ctx.db.close()


# ---------------------------------------------------------------- the view
async def test_show_the_garage_camera_over_tcp_with_its_password_then_close(env: Env, caplog: Any) -> None:
    caplog.set_level(logging.DEBUG, logger="littlebot.homecams")
    res = await env.svc.show("the garage camera", source="voice")
    assert res["ok"] and res["camera"] == "Garage" and res["state"] == "starting"
    argv = env.launcher.proc.argv
    assert argv[-3:-1] == ["-rtsp_transport", "tcp"] and "-an" in argv  # the sound is off by default
    assert argv[-1] == "rtsp://littlebot:p%40ss%3Aw0rd%2F%231@192.168.2.23/live0"
    holder = env.ctx.arbiter.holder(Resource.SCREEN)
    assert holder is not None and holder.owner == "homecams"
    # ffplay may print the address with the password: never logged as it is
    env.launcher.proc.say(f"[rtsp @ 0x1] Opening 'rtsp://littlebot:{PASSWORD}@192.168.2.23/live0' for reading")
    env.launcher.proc.say("Created 2304x1296 texture with SDL_PIXELFORMAT_IYUV.")  # H.265: no "Reinit context"
    await env.until(lambda: env.svc.status()["state"] == "showing")
    assert PASSWORD not in caplog.text and "p%40ss" not in caplog.text and "rtsp://***@192.168.2.23" in caplog.text
    assert [t for t, _ in env.events] == [STARTED, SHOWING]
    assert await env.svc.close("parent") is True
    assert env.events[-1] == (STOPPED, {"camera": "Garage", "reason": "parent", "code": None})
    assert env.ctx.arbiter.holder(Resource.SCREEN) is None


async def test_other_names_and_one_camera(env: Env) -> None:
    for name in ("outdoor", "the outside camera", "Garage", None, "kitchen"):  # one camera: any name means it
        assert env.svc.pick(name) == {"uid": "garage", "name": "Garage"}, name


async def test_two_cameras_are_told_apart_by_name_and_other_name(tmp_path: Path) -> None:
    e = Env(tmp_path, [GARAGE, {"name": "Back yard", "aliases": ["garden"], "url": "rtsp://192.168.2.40:8554/live0"}])
    assert e.svc.pick("outdoor")["name"] == "Garage" and e.svc.pick("garden")["name"] == "Back yard"
    assert e.svc.pick("yard camera")["name"] == "Back yard" and e.svc.pick("kitchen") is None
    assert e.svc.stream_url("back-yard") == "rtsp://192.168.2.40:8554/live0"  # no username: none in the address
    e.ctx.db.close()


async def test_no_picture_says_whether_the_camera_can_be_reached(tmp_path: Path) -> None:
    with socket.socket() as srv:  # something answers on the "camera's" port: reachable, but no picture
        srv.bind(("127.0.0.1", 0))
        srv.listen()
        port = srv.getsockname()[1]
        e = Env(tmp_path, [{**GARAGE, "url": f"rtsp://127.0.0.1:{port}/live0"}])
        await e.svc.start()
        assert (await e.svc.show())["ok"]
        await e.until(lambda: any(t == STOPPED for t, _ in e.events))
        assert e.events[-1][1] == {"camera": "Garage", "reason": "the camera isn't sending its picture",
                                   "code": NO_STREAM}
    e.events.clear()
    with socket.socket() as s:  # a closed port: can't be reached
        s.bind(("127.0.0.1", 0))
        closed = s.getsockname()[1]
    write(e.file, [{**GARAGE, "url": f"rtsp://127.0.0.1:{closed}/live0"}])
    assert (await e.svc.show())["ok"]
    await e.until(lambda: any(t == STOPPED for t, _ in e.events))
    assert e.events[-1][1]["reason"] == "the camera can't be reached"
    await e.svc.stop()
    e.ctx.db.close()


async def test_stop_all_and_the_parents_switch_close_it(env: Env) -> None:
    assert (await env.svc.show())["ok"]
    env.ctx.bus.publish(Topics.STOP_ALL, {}, source="test")
    await env.until(lambda: not env.svc.active)
    assert (await env.svc.show())["ok"]
    env.ctx.settings.set("homecams.enabled", False)
    await env.until(lambda: not env.svc.active)
    assert (await env.svc.show())["error"] == "disabled"


# ---------------------------------------------------------------- the cameras file
async def test_not_set_up_a_file_others_can_read_and_a_broken_file(tmp_path: Path, caplog: Any) -> None:
    e = Env(tmp_path)
    assert e.svc.offered() is False and (await e.svc.show())["error"] == "not_set_up"
    assert "setup_camera.py" in e.svc.status()["setup_command"]
    write(e.file, [GARAGE], mode=0o644)
    with caplog.at_level(logging.WARNING, logger="littlebot.homecams"):
        assert e.svc.cameras() == [] and e.svc.status()["problem"].startswith("cameras.json can be read by other")
    assert PASSWORD not in caplog.text
    write(e.file, [{"name": "No address"}, {"name": "Web", "url": "http://192.168.2.23/x"}])
    assert e.svc.cameras() == [] and e.svc.status()["problem"] == "cameras.json has no usable camera"
    write(e.file, [GARAGE])
    assert e.svc.cameras() == [{"uid": "garage", "name": "Garage"}] and e.svc.offered()  # picked up, no restart
    e.ctx.db.close()


async def test_no_password_or_address_secret_in_the_status(env: Env) -> None:
    st = json.dumps(env.svc.status())
    assert PASSWORD not in st and "littlebot:" not in st and "rtsp" not in st
    assert env.svc.status()["cameras"] == [{"name": "Garage", "host": "192.168.2.23"}]


def test_the_test_context_never_points_at_the_real_file() -> None:
    ctx = make_test_context()
    svc = HomeCamService(ctx, screen=True)
    assert svc._file != ctx.config.data_path / "cameras.json" and "littlebot-test-" in str(svc._file)
    ctx.db.close()


# ---------------------------------------------------------------- the voice
async def test_the_voice_tools(env: Env) -> None:
    from littlebot.skills.homecams import HomeCameras

    skill = HomeCameras(env.ctx)
    assert skill.available() and "Garage" in str(skill.tools()[0]) and skill.hearing_words() == ["Garage"]
    out = await skill.run("show_home_camera", {"camera": "outdoor"})
    assert "Garage camera is coming up" in out
    out = await skill.run("close_home_camera", {})
    assert "closed" in out or "wasn't" in out or "no camera" in out
    env.ctx.settings.set("homecams.enabled", False)
    assert not skill.available()
    assert "switched off" in await skill.run("show_home_camera", {})


# ---------------------------------------------------------------- the screen's row
def test_the_settings_rows_name_the_camera(env: Env) -> None:
    from littlebot.screens.cards.settings import RobotLink, SettingsCard

    link = RobotLink(env.ctx)
    assert link.features()["homecams"].state == "ready"
    card = SettingsCard({"tab": "apps"}, link=link)
    assert card._row_words("homecams") == ("Garage camera", "Live, from the home network")
    env.ctx.settings.set("homecams.enabled", False)
    card.refresh()
    assert card.feature("homecams").state == "off" and card._row_words("homecams")[0] == "Home camera"


# ---------------------------------------------------------------- the setup script
def _script() -> Any:
    spec = importlib.util.spec_from_file_location("setup_camera_under_test", PROJECT_ROOT / "scripts" / "setup_camera.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_setup_asks_tries_and_saves_privately(tmp_path: Path, monkeypatch: Any, capsys: Any) -> None:
    mod = _script()
    monkeypatch.setattr(mod, "data_dir", lambda: tmp_path)
    answers = iter(["", "", "rtsp://admin:typed@192.168.2.23/live0", ""])  # Garage, its other names, the address
    monkeypatch.setattr("builtins.input", lambda prompt="": next(answers))
    monkeypatch.setattr(mod.getpass, "getpass", lambda prompt="": pytest.fail("the password was in the address"))
    tried: list[str] = []
    monkeypatch.setattr(mod, "probe", lambda url: tried.append(url) or (True, "hevc video, 2304x1296, aac sound"))
    assert mod.main([]) == 0
    assert tried == ["rtsp://admin:typed@192.168.2.23/live0"]
    saved = json.loads((tmp_path / "cameras.json").read_text())["cameras"]
    assert saved == [{"name": "Garage", "aliases": ["outdoor", "outside"], "url": "rtsp://192.168.2.23/live0",
                      "username": "admin", "password": "typed"}]
    assert stat.S_IMODE((tmp_path / "cameras.json").stat().st_mode) == 0o600
    out = capsys.readouterr().out
    assert "It works: hevc video" in out and "typed" not in out

    # again, with the password typed at the hidden prompt: the same camera is replaced, not added twice
    answers = iter(["garage", "", "192.168.2.24/live0", "me"])
    monkeypatch.setattr("builtins.input", lambda prompt="": next(answers))
    monkeypatch.setattr(mod.getpass, "getpass", lambda prompt="": "s3cret!")
    assert mod.main([]) == 0
    saved = json.loads((tmp_path / "cameras.json").read_text())["cameras"]
    assert len(saved) == 1 and saved[0]["url"] == "rtsp://192.168.2.24/live0" and saved[0]["password"] == "s3cret!"
    assert tried[-1] == "rtsp://me:s3cret%21@192.168.2.24/live0"
    assert mod.main(["--list"]) == 0 and "s3cret" not in capsys.readouterr().out
    assert mod.main(["--remove", "Garage"]) == 0
    assert json.loads((tmp_path / "cameras.json").read_text())["cameras"] == []


def test_setup_refuses_to_save_a_failed_try_unless_asked(tmp_path: Path, monkeypatch: Any) -> None:
    mod = _script()
    monkeypatch.setattr(mod, "data_dir", lambda: tmp_path)
    answers = iter(["Garage", "", "not an address", "rtsp://192.168.2.23/live0", "admin", "n"])
    monkeypatch.setattr("builtins.input", lambda prompt="": next(answers))
    monkeypatch.setattr(mod.getpass, "getpass", lambda prompt="": "wrong")
    monkeypatch.setattr(mod, "probe", lambda url: (False, "the username or password was refused (401 Unauthorized)"))
    assert mod.main([]) == 1 and not (tmp_path / "cameras.json").exists()
