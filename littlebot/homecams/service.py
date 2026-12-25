"""HomeCamService: a home camera's live picture (RTSP, e.g. the Eufy Outdoor Cam Pro in the garage) on LittleBot's screen.

Public API (``ctx.homecams``; used by the voice's tools, littlebot/skills/homecams.py, the screen's settings and the
dashboard): the same as the baby camera's (littlebot/nanit/service.py, whose view this is: ffplay full screen over the
face, one lease on the screen at mirroring's priority, closed by STOP ALL, sleep, a video or game, the parent's switch
``homecams.enabled``, no picture in time, and after ``homecams.max_minutes``)::

    await homecams.show(camera=None, *, source="voice") -> {"ok", "camera", "state", "error", "detail", "already"}
    await homecams.close(reason) / homecams.close_view(reason)
    homecams.status(), homecams.check(), homecams.cameras(), homecams.pick(name), homecams.offered()

The cameras
-----------
``data/cameras.json`` (chmod 600, written by ``scripts/setup_camera.py``, which asks for the address and the
stream's username and password and tries the stream first)::

    {"cameras": [{"name": "Garage", "aliases": ["outdoor", "outside"], "url": "rtsp://192.168.2.23/live0",
                  "username": "...", "password": "..."}]}

The camera streams on the home network by itself (Eufy: the camera's Settings, Storage, NAS (RTSP), Continuous,
Digest): nothing goes through Eufy's cloud. A file others can read is not used (the log says so, never what is in
it). The password reaches ffplay's command line only (ffplay has no other way to take it) and never the log, the
dashboard or the bus: ffplay's lines are logged at DEBUG with it taken out.

The view
--------
``ffplay ... -rtsp_transport tcp rtsp://user:password@host/path``: TCP, so a busy Wi-Fi loses no pieces of the
picture. The picture is on the screen when the decoder starts (H.264's "Reinit context to WxH") or ffplay makes its
texture ("Created WxH texture", H.265 too). No picture by ``homecams.start_timeout_seconds``: the view closes and
says whether the camera could be reached at all.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import socket
import stat
from pathlib import Path
from typing import Any
from urllib.parse import quote, urlsplit, urlunsplit

from littlebot.nanit.service import NanitService

log = logging.getLogger("littlebot.homecams")

STARTED = "homecams.started"  # {camera, source}
SHOWING = "homecams.showing"  # {camera}
STOPPED = "homecams.stopped"  # {camera, reason, code}
FILE = "cameras.json"
SETUP_COMMAND = "cd ~/LittleBot && .venv/bin/python scripts/setup_camera.py"
MAX_CAMERAS = 8
MAX_FILE_BYTES = 64 * 1024
REACH_TIMEOUT_S = 2.0
PICTURE = re.compile(r"\bReinit context to \d+x\d+|\bCreated \d+x\d+ texture\b|^\s*Input #0\b")
SECRET_IN_URL = re.compile(r"(rtsps?://)\S*@", re.I)  # up to the last "@" before the host

ERRORS = {
    "unavailable": "The home cameras can't be shown on this robot.",
    "disabled": "The home cameras are switched off on the dashboard.",
    "not_set_up": f"No home camera is set up on LittleBot yet. On the robot, run: {SETUP_COMMAND}",
    "no_player": "ffplay isn't installed on LittleBot (it comes with ffmpeg: sudo apt install ffmpeg).",
    "not_running": "The camera can't be reached.",
    "no_cameras": f"No home camera is set up on LittleBot yet. On the robot, run: {SETUP_COMMAND}",
    "no_such_camera": "There's no home camera with that name.",
    "not_ready": "LittleBot has an error right now.",
    "busy": "LittleBot's screen is busy with something more important right now.",
    "failed": "The camera view didn't start.",
}


class HomeCamService(NanitService):
    name = "homecams"
    TAG = "homecams"
    SETTING = "homecams"
    TOPICS = (STARTED, SHOWING, STOPPED)
    OPENED = "a camera opened"
    ERRORS = ERRORS
    PICTURE = PICTURE
    SKIP_WORDS = frozenset({"the", "a", "my", "our", "camera", "cameras", "cam", "cams", "s", "security", "eufy",
                            "video", "live", "feed", "view", "show", "me"})
    _log = log

    def __init__(self, ctx: Any, *, cameras_file: str | os.PathLike[str] | None = None, **kw: Any) -> None:
        super().__init__(ctx, **kw)
        extras = getattr(ctx, "extras", None) or {}
        self._file = Path(cameras_file or extras.get("homecams_file") or ctx.config.data_path / FILE)
        self._cache: tuple[tuple[float, int, int], list[dict[str, Any]], str | None] | None = None
        self._said: str | None = None  # the file's problem, logged once

    @staticmethod
    def _config(ctx: Any) -> Any:
        return ctx.config.homecams

    # ================================================================ the cameras
    def _load(self) -> tuple[list[dict[str, Any]], str | None]:
        """The cameras in ``data/cameras.json`` (with their secrets: only for the stream's address), and a problem
        with the file (None: fine or no file)."""
        try:
            st = self._file.stat()
        except OSError:
            return [], None
        key = (st.st_mtime, st.st_size, st.st_mode)
        if self._cache is not None and self._cache[0] == key:
            return self._cache[1], self._cache[2]
        cams: list[dict[str, Any]] = []
        problem: str | None = None
        if os.name == "posix" and st.st_mode & (stat.S_IRWXG | stat.S_IRWXO):
            problem = f"{FILE} can be read by other users (mode {stat.S_IMODE(st.st_mode):o}): not used; run chmod 600 on it"
        elif st.st_size > MAX_FILE_BYTES:
            problem = f"{FILE} is too big"
        else:
            try:
                raw = json.loads(self._file.read_text(encoding="utf-8"))
                items = raw.get("cameras") if isinstance(raw, dict) else None
                for item in items if isinstance(items, list) else []:
                    cam = _camera(item)
                    if cam is not None and not any(c["uid"] == cam["uid"] for c in cams):
                        cams.append(cam)
                    if len(cams) >= MAX_CAMERAS:
                        break
                if not cams:
                    problem = f"{FILE} has no usable camera"
            except (OSError, ValueError, AttributeError):
                problem = f"{FILE} can't be read"
        if problem and problem != self._said:
            log.warning("homecams: %s", problem)
        self._said = problem
        self._cache = (key, cams, problem)
        return cams, problem

    def cameras(self) -> list[dict[str, str]]:
        """[{uid, name}] (never an address or a secret)."""
        return [{"uid": c["uid"], "name": c["name"]} for c in self._load()[0]]

    def _camera_by_uid(self, uid: str) -> dict[str, Any] | None:
        return next((c for c in self._load()[0] if c["uid"] == uid), None)

    def pick(self, camera: Any = None) -> dict[str, str] | None:
        """By name or another name it has ("outdoor" for the garage camera); the first with no name."""
        found = super().pick(camera)
        want = set(self._words(camera))
        if want and found is not None and not (want & set(self._words(found["name"]))):
            found = None  # super() picks the only camera for any name: an alias must match first
        if found is None and want:
            for c in self._load()[0]:
                if any(want & set(self._words(a)) for a in c["aliases"]):
                    return {"uid": c["uid"], "name": c["name"]}
            cams = self.cameras()
            return cams[0] if len(cams) == 1 else None
        return found

    def setup_parts(self) -> dict[str, bool]:
        cams, _problem = self._load()
        return {"cameras": bool(cams)}

    # ================================================================ the stream
    async def refresh(self, force: bool = False) -> str:
        return "active"  # no bridge: the camera streams by itself

    async def _ready(self) -> bool:
        return True  # tried by ffplay itself; a camera out of reach is said when no picture comes

    def stream_url(self, uid: str) -> str:
        cam = self._camera_by_uid(uid)
        if cam is None:
            return ""
        parts = urlsplit(cam["url"])
        host = parts.hostname or ""
        if ":" in host:
            host = f"[{host}]"
        netloc = host + (f":{parts.port}" if parts.port else "")
        if cam["username"]:
            netloc = f"{quote(cam['username'], safe='')}:{quote(cam['password'], safe='')}@{netloc}"
        return urlunsplit((parts.scheme, netloc, parts.path, parts.query, ""))

    def ffplay_command(self, uid: str) -> list[str]:
        argv = super().ffplay_command(uid)
        return [*argv[:-1], "-rtsp_transport", "tcp", argv[-1]]

    def _scrub(self, line: str) -> str:  # type: ignore[override]
        """ffplay's line without any camera's password (as typed, or as it is in the address)."""
        for cam in self._load()[0]:
            for secret in (cam["password"], quote(cam["password"], safe="")):
                if len(secret) >= 3:
                    line = line.replace(secret, "***")
        return SECRET_IN_URL.sub(r"\1***@", line)

    async def _no_picture_reason(self) -> str:
        v = self._view
        cam = self._camera_by_uid(v.camera["uid"]) if v is not None else None
        if cam is not None and not await asyncio.to_thread(_reachable, cam["url"]):
            return "the camera can't be reached"
        return "the camera isn't sending its picture"

    # ================================================================ status
    def status(self) -> dict[str, Any]:
        out = super().status()
        for k in ("bridge", "bridge_running", "status_command"):
            out.pop(k, None)
        cams, problem = self._load()
        out.update({"setup_command": SETUP_COMMAND, "problem": problem,
                    "cameras": [{"name": c["name"], "host": urlsplit(c["url"]).hostname or ""} for c in cams]})
        return out


def _camera(item: Any) -> dict[str, Any] | None:
    """One camera from the file, cleaned; None if it isn't one (no name, no rtsp:// address)."""
    if not isinstance(item, dict):
        return None
    name = re.sub(r"[^\w '\-.]", "", str(item.get("name") or ""))[:40].strip()
    url = str(item.get("url") or "").strip()
    try:
        parts = urlsplit(url)
    except ValueError:
        return None
    if not name or parts.scheme.lower() not in ("rtsp", "rtsps") or not parts.hostname:
        return None
    user = str(item.get("username") or (parts.username or ""))[:100]
    password = str(item.get("password") or (parts.password or ""))[:200]
    clean = urlunsplit((parts.scheme.lower(), parts.hostname + (f":{parts.port}" if parts.port else ""),
                        parts.path, parts.query, ""))
    uid = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-") or "camera"
    aliases = [re.sub(r"[^\w '\-.]", "", str(a))[:40].strip() for a in item.get("aliases") or []
               if isinstance(a, str)][:8]
    return {"uid": uid, "name": name, "url": clean, "username": user, "password": password,
            "aliases": [a for a in aliases if a]}


def _reachable(url: str) -> bool:
    """True when something answers on the camera's RTSP port (it's on and on the network)."""
    parts = urlsplit(url)
    try:
        with socket.create_connection((parts.hostname or "", parts.port or 554), timeout=REACH_TIMEOUT_S):
            return True
    except (OSError, ValueError):
        return False


__all__ = ["ERRORS", "FILE", "SETUP_COMMAND", "SHOWING", "STARTED", "STOPPED", "HomeCamService"]
