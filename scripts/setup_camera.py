#!/usr/bin/env python3
"""Add a home camera to LittleBot (one that streams on the home network: RTSP), so "show me the garage camera" works.

    cd ~/LittleBot && .venv/bin/python scripts/setup_camera.py          # asks, tries the picture, saves
    .venv/bin/python scripts/setup_camera.py --list                     # the cameras (never a password)
    .venv/bin/python scripts/setup_camera.py --remove Garage

It asks for the camera's name ("Garage"), other names people may use for it ("outdoor, outside"), the address the
camera's app shows (Eufy: the camera's Settings, Storage, NAS (RTSP): rtsp://192.168.2.23/live0), and the stream's
username and password (the password at a hidden prompt: it never appears on the screen, in the shell history or in
LittleBot's logs). It tries the stream with ffprobe first, then saves data/cameras.json, readable only by you
(chmod 600). LittleBot sees the change by itself: no restart needed.

Over ssh, use -t so it can ask: ssh -t alisial3@littlebot.local "cd ~/LittleBot && .venv/bin/python scripts/setup_camera.py"
"""

from __future__ import annotations

import argparse
import getpass
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any
from urllib.parse import quote, urlsplit, urlunsplit

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

FILE = "cameras.json"
PROBE_TIMEOUT_S = 20
SECRET_IN_URL = re.compile(r"(rtsps?://)\S*@", re.I)  # up to the last "@" before the host


def data_dir() -> Path:
    try:
        from littlebot.core.config import load_config

        return load_config(include_local=True).data_path
    except Exception:  # noqa: BLE001 - a broken config: the default folder
        return REPO_ROOT / "data"


def read(path: Path) -> list[dict[str, Any]]:
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    cams = raw.get("cameras") if isinstance(raw, dict) else None
    return [c for c in cams if isinstance(c, dict)] if isinstance(cams, list) else []


def write(path: Path, cams: list[dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        json.dump({"cameras": cams}, fh, indent=2)
        fh.write("\n")
    os.chmod(tmp, 0o600)
    tmp.replace(path)


def clean_address(text: str) -> tuple[str, str, str] | None:
    """(the address without a username and password, and any username and password typed into it) or None."""
    text = text.strip()
    if "://" not in text:
        text = "rtsp://" + text
    try:
        parts = urlsplit(text)
        port = parts.port
    except ValueError:
        return None
    if parts.scheme.lower() not in ("rtsp", "rtsps") or not parts.hostname:
        return None
    host = parts.hostname + (f":{port}" if port else "")
    return (urlunsplit((parts.scheme.lower(), host, parts.path or "/", parts.query, "")),
            parts.username or "", parts.password or "")


def stream_url(address: str, username: str, password: str) -> str:
    if not username:
        return address
    scheme, rest = address.split("://", 1)
    return f"{scheme}://{quote(username, safe='')}:{quote(password, safe='')}@{rest}"


def probe(url: str) -> tuple[bool, str]:
    """(it works, what ffprobe saw or why not): the camera's picture, asked once over TCP."""
    ffprobe = shutil.which("ffprobe")
    if ffprobe is None:
        return False, "ffprobe isn't installed (sudo apt install ffmpeg)"
    cmd = [ffprobe, "-v", "error", "-rtsp_transport", "tcp", "-timeout", "10000000", "-show_entries",
           "stream=codec_type,codec_name,width,height", "-of", "json", url]
    try:
        out = subprocess.run(cmd, capture_output=True, text=True, timeout=PROBE_TIMEOUT_S, check=False)
    except subprocess.TimeoutExpired:
        return False, "no answer within 20 seconds"
    except OSError as e:
        return False, str(e)
    if out.returncode != 0:
        why = SECRET_IN_URL.sub(r"\1***@", (out.stderr or "").strip().splitlines()[-1] if out.stderr.strip() else "")
        if "401" in why or "Unauthorized" in why:
            return False, "the username or password was refused (401 Unauthorized)"
        return False, why or f"ffprobe failed ({out.returncode})"
    try:
        streams = json.loads(out.stdout).get("streams") or []
    except ValueError:
        streams = []
    video = next((s for s in streams if s.get("codec_type") == "video"), None)
    if video is None:
        return False, "the camera answered but sent no picture"
    audio = next((s for s in streams if s.get("codec_type") == "audio"), None)
    seen = f"{video.get('codec_name')} video, {video.get('width')}x{video.get('height')}"
    return True, seen + (f", {audio.get('codec_name')} sound" if audio else ", no sound")


def ask(prompt: str, default: str = "") -> str:
    answer = input(f"{prompt}{f' [{default}]' if default else ''}: ").strip()
    return answer or default


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--list", action="store_true", help="the cameras (never a password)")
    p.add_argument("--remove", metavar="NAME", help="remove the camera called NAME")
    args = p.parse_args(argv)
    path = data_dir() / FILE
    cams = read(path)
    if args.list:
        if not cams:
            print("No home camera yet.")
        for c in cams:
            others = ", ".join(c.get("aliases") or [])
            print(f"  {c.get('name')}: {c.get('url')}{f' (also: {others})' if others else ''}")
        return 0
    if args.remove:
        keep = [c for c in cams if str(c.get("name", "")).lower() != args.remove.strip().lower()]
        if len(keep) == len(cams):
            print(f"There's no camera called {args.remove!r}.")
            return 1
        write(path, keep)
        print(f"Removed {args.remove}.")
        return 0

    try:
        print("Add a home camera. Press Ctrl-C to stop without saving.\n")
        name = re.sub(r"[^\w '\-.]", "", ask("The camera's name", "Garage"))[:40].strip()
        if not name:
            print("It needs a name. Nothing saved.")
            return 1
        default_aliases = "outdoor, outside" if name.lower() == "garage" else ""
        aliases = [a.strip() for a in ask("Other names for it, with commas (Enter: none)", default_aliases).split(",")
                   if a.strip()][:8]
        cleaned = None
        while cleaned is None:
            cleaned = clean_address(ask("The address the camera's app shows (rtsp://...)"))
            if cleaned is None:
                print("  That isn't an rtsp:// address. Eufy: the camera's Settings, Storage, NAS (RTSP).")
        address, url_user, url_password = cleaned
        username = ask("The stream's username", url_user)
        password = url_password or getpass.getpass("The stream's password (hidden): ")
    except (EOFError, KeyboardInterrupt):
        print("\nNothing saved.")
        return 1

    print(f"\nTrying {address} ...")
    works, seen = probe(stream_url(address, username, password))
    if works:
        print(f"  It works: {seen}.")
    else:
        print(f"  It didn't work: {seen}.")
        print("  Check: the camera is on, NAS (RTSP) is switched on in its app, and the address, username and")
        print("  password match what the app shows.")
        try:
            if input("Save it anyway? [y/N]: ").strip().lower() not in ("y", "yes"):
                print("Nothing saved.")
                return 1
        except (EOFError, KeyboardInterrupt):
            print("\nNothing saved.")
            return 1

    entry = {"name": name, "aliases": aliases, "url": address, "username": username, "password": password}
    cams = [c for c in cams if str(c.get("name", "")).lower() != name.lower()] + [entry]
    write(path, cams)
    print(f"\nSaved {name} in data/{FILE} (only you can read it). LittleBot picks it up by itself.")
    print(f'Try it: "Hey LittleBot, show me the {name.lower()} camera", or the dashboard\'s Assistant page, Home cameras.')
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
