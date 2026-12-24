"""Away from home: the dashboard through Tailscale (docs/REMOTE.md).

The dashboard never listens on the internet. It stays on 127.0.0.1 (or the home Wi-Fi with ``lan_access``), and
``tailscale serve`` on the robot passes requests on from the family's own Tailscale devices only, at
``https://<robot>.<tailnet>.ts.net`` (a real certificate; scripts/setup_tailscale.sh sets it up):

    phone (Tailscale on)  --WireGuard-->  tailscaled on the robot  --http-->  127.0.0.1:8765 (this dashboard)

What tailscale serve does to a request (checked in its source, ipn/ipnlocal/serve.go): the ``Host`` header stays the
robot's ``.ts.net`` name, so the browser's ``Origin`` matches it and the CSRF / Origin checks work unchanged; the
connection comes from 127.0.0.1; it adds ``Tailscale-User-Login`` (who, after removing any such header the client
sent itself) and, for Tailscale **Funnel** (the public internet), ``Tailscale-Funnel-Request``.

This module only *reads* Tailscale's state (``tailscale status --json`` and ``tailscale serve status --json``, a few
times a minute at most) and turns it into :class:`RemoteInfo`:

* the dashboard answers the ``.ts.net`` name only while serve really points at this dashboard's port and **no
  Funnel** is on (deps.HostAllowlist); a request marked as coming through Funnel is refused whatever the state says
  (app.RequestGuard);
* photo share links, the doorbell's hook address and the dashboard's own address list put the ``.ts.net`` address
  first (:func:`link_bases`), so they open on a phone away from home too.

Nothing here changes Tailscale: setting it up (and switching it off) is the script's job, with the owner's ``sudo``.
"""

from __future__ import annotations

import asyncio
import dataclasses
import json
import logging
import subprocess
import time
from typing import Any
from urllib.parse import urlsplit

log = logging.getLogger("littlebot.dashboard.remote")

FUNNEL_HEADER = "tailscale-funnel-request"  # set by tailscale serve on requests that came through Funnel
USER_HEADER = "tailscale-user-login"  # who (their Tailscale login), set by tailscale serve; absent for tagged devices
CHECK_TIMEOUT_S = 4.0
LOOPBACK = ("127.0.0.1", "localhost", "::1")

# Why away-from-home access isn't working, in the parent's words (the dashboard shows these).
REASONS = {
    "off": "Switched off in LittleBot's settings (dashboard.remote: off).",
    "not_installed": "Tailscale isn't installed on LittleBot. Run scripts/setup_tailscale.sh on the robot.",
    "not_running": "Tailscale isn't connected on LittleBot. Run scripts/setup_tailscale.sh up on the robot.",
    "no_name": "Tailscale has no name for LittleBot yet (MagicDNS off?). See docs/REMOTE.md.",
    "not_serving": "Tailscale is connected, but isn't passing the dashboard on. Run scripts/setup_tailscale.sh serve.",
    "funnel": "Tailscale Funnel is on, which puts things on the public internet. LittleBot refuses to be reached that "
              "way: run 'tailscale funnel reset' on the robot.",
    "no_permission": "LittleBot can't read Tailscale's settings. Run scripts/setup_tailscale.sh operator once.",
    "error": "Tailscale didn't answer. See the log on the robot.",
}


@dataclasses.dataclass(frozen=True)
class RemoteInfo:
    """What Tailscale says right now (all empty until the first check)."""

    installed: bool = False
    state: str = ""  # Tailscale's BackendState: Running | NeedsLogin | Stopped | Starting | NoState ...
    name: str = ""  # the robot's MagicDNS name ("littlebot.tail1234.ts.net"), lower case, no trailing dot
    ips: tuple[str, ...] = ()  # its Tailscale addresses (100.x.y.z, fd7a:...)
    serving: bool = False  # https://<name>/ is passed on to this dashboard's port
    funnel: bool = False  # Funnel is on for this robot: NEVER answered
    problem: str | None = "not_checked"  # a REASONS key (None: it works)
    checked_at: float = 0.0

    @property
    def usable(self) -> bool:
        return self.problem is None

    @property
    def url(self) -> str:
        """``https://<name>/`` while it works, else ""."""
        return f"https://{self.name}/" if self.usable else ""

    def public(self) -> dict[str, Any]:
        return {"installed": self.installed, "state": self.state or None, "name": self.name or None,
                "url": self.url or None, "serving": self.serving, "funnel": self.funnel, "working": self.usable,
                "problem": self.problem, "problem_detail": REASONS.get(self.problem or "", None),
                "checked_at": self.checked_at or None}


def parse_status(data: Any) -> tuple[str, str, tuple[str, ...]]:
    """``tailscale status --json`` -> (BackendState, this machine's DNS name without the dot, its addresses)."""
    if not isinstance(data, dict):
        return "", "", ()
    me = data.get("Self") if isinstance(data.get("Self"), dict) else {}
    name = str(me.get("DNSName") or "").strip().lower().rstrip(".")
    ips = tuple(str(i) for i in (me.get("TailscaleIPs") or []) if isinstance(i, str))
    return str(data.get("BackendState") or ""), name, ips


def _points_here(target: Any, port: int) -> bool:
    """A serve handler's ``Proxy`` ("http://127.0.0.1:8765", "localhost:8765", "8765") is this dashboard."""
    if not isinstance(target, str) or not target.strip():
        return False
    t = target.strip().lower()
    if t.isdigit():
        return int(t) == port
    if "://" not in t:
        t = "http://" + t
    parts = urlsplit(t)
    try:
        p = parts.port
    except ValueError:
        return False
    return parts.scheme == "http" and (parts.hostname or "") in LOOPBACK and p == port


def parse_serve(data: Any, name: str, port: int) -> tuple[bool, bool]:
    """``tailscale serve status --json`` -> (https://<name>/ goes to ``port``, Funnel is on anywhere on this robot).

    Funnel anywhere counts: whatever is on the public internet could pass requests on to the dashboard."""
    if not isinstance(data, dict):
        return False, False
    funnel = any(bool(v) for v in (data.get("AllowFunnel") or {}).values()) if isinstance(data.get("AllowFunnel"), dict) \
        else bool(data.get("AllowFunnel"))
    serving = False
    web = data.get("Web") if isinstance(data.get("Web"), dict) else {}
    for hostport, conf in web.items():
        host, _, hp = str(hostport).lower().rpartition(":")
        if host.rstrip(".") != name or hp != "443" or not isinstance(conf, dict):
            continue
        handlers = conf.get("Handlers") if isinstance(conf.get("Handlers"), dict) else {}
        root = handlers.get("/")
        if isinstance(root, dict) and _points_here(root.get("Proxy"), port):
            serving = True
    return serving, funnel


def _run_json(cmd: list[str], timeout: float) -> tuple[Any, str | None]:
    """Run a read-only tailscale command: (its JSON, None) or (None, a REASONS key)."""
    try:
        out = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, check=False)
    except FileNotFoundError:
        return None, "not_installed"
    except (OSError, subprocess.TimeoutExpired) as e:
        log.info("remote: %s didn't answer (%s)", " ".join(cmd[:3]), type(e).__name__)
        return None, "error"
    if out.returncode != 0:
        err = (out.stderr or out.stdout or "").strip().splitlines()
        first = err[0][:200] if err else f"exit {out.returncode}"
        low = first.lower()
        if "access denied" in low or "permission" in low or "operator" in low:
            return None, "no_permission"
        if "not running" in low or "failed to connect" in low or "doesn't appear to be running" in low:
            return None, "not_running"
        log.info("remote: %s failed: %s", " ".join(cmd[:3]), first)
        return None, "error"
    text = (out.stdout or "").strip()
    if not text:
        return {}, None
    try:
        return json.loads(text), None
    except ValueError:
        return None, "error"


def probe(port: int, *, command: str = "tailscale", timeout: float = CHECK_TIMEOUT_S,
          clock: Any = time.time) -> RemoteInfo:
    """Ask Tailscale (blocking; a few ms when it runs, ``timeout`` at most per command)."""
    now = float(clock())
    status, why = _run_json([command, "status", "--json"], timeout)
    if why is not None:
        return RemoteInfo(installed=why != "not_installed", problem=why, checked_at=now)
    state, name, ips = parse_status(status)
    if state != "Running":
        return RemoteInfo(installed=True, state=state, name=name, ips=ips, problem="not_running", checked_at=now)
    if not name:
        return RemoteInfo(installed=True, state=state, ips=ips, problem="no_name", checked_at=now)
    serve, why = _run_json([command, "serve", "status", "--json"], timeout)
    if why is not None:
        return RemoteInfo(installed=True, state=state, name=name, ips=ips, problem=why, checked_at=now)
    serving, funnel = parse_serve(serve, name, port)
    problem = "funnel" if funnel else None if serving else "not_serving"
    return RemoteInfo(installed=True, state=state, name=name, ips=ips, serving=serving, funnel=funnel,
                      problem=problem, checked_at=now)


class RemoteAccess:
    """The dashboard's view of Tailscale: :attr:`info` (cached), refreshed by :meth:`refresh` / :meth:`run`."""

    def __init__(self, cfg: Any, *, port: int | None = None, prober: Any = None) -> None:
        self.cfg = cfg
        self.port = int(port if port is not None else getattr(cfg, "port", 8765))
        self._probe = prober or probe
        self.info = RemoteInfo(problem="off") if self.mode == "off" else RemoteInfo()
        self._last_problem: str | None = "not_checked"
        self._lock = asyncio.Lock()

    @property
    def mode(self) -> str:
        return str(getattr(self.cfg, "remote", "auto") or "auto")

    @property
    def every(self) -> float:
        return max(10.0, float(getattr(self.cfg, "remote_check_seconds", 60.0) or 60.0))

    def name(self) -> str:
        """The ``.ts.net`` name the dashboard may answer to ("" while it mustn't)."""
        return self.info.name if self.info.usable else ""

    async def refresh(self) -> RemoteInfo:
        if self.mode == "off":
            self.info = RemoteInfo(problem="off", checked_at=time.time())
            return self.info
        async with self._lock:
            cmd = str(getattr(self.cfg, "tailscale_command", "tailscale") or "tailscale")
            info = await asyncio.to_thread(self._probe, self.port, command=cmd)
            self.info = info
        if info.problem != self._last_problem:  # log changes only
            if info.usable:
                log.info("remote: away-from-home access works at %s (Tailscale)", info.url)
            elif info.problem == "funnel":
                log.warning("remote: Tailscale Funnel is on: the dashboard refuses the .ts.net name until it is off "
                            "(tailscale funnel reset)")
            elif self._last_problem is None or info.problem not in ("not_installed", "not_checked"):
                log.info("remote: away-from-home access is off (%s)", info.problem)
            self._last_problem = info.problem
        return info

    async def run(self) -> None:
        """Check now, then every ``remote_check_seconds`` until cancelled."""
        while True:
            try:
                await self.refresh()
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001 - never stop the dashboard over Tailscale
                log.exception("remote: checking Tailscale failed")
            await asyncio.sleep(self.every if self.info.installed else max(self.every, 600.0))


def via_tailscale(request: Any, remote: RemoteAccess | None) -> bool:
    """This request came in through tailscale serve (the robot's ``.ts.net`` name, from 127.0.0.1)."""
    if remote is None or not remote.name():
        return False
    host = (request.headers.get("host") or "").lower().rstrip(".")
    host = host.split(":")[0] if not host.startswith("[") else host
    client = request.client.host if request.client else ""
    return host == remote.name() and client in LOOPBACK


def who(request: Any, remote: RemoteAccess | None) -> str:
    """A short label for logs: "ali@example.com via Tailscale", or the client's address."""
    client = request.client.host if request.client else "unknown"
    if via_tailscale(request, remote):
        login = (request.headers.get(USER_HEADER) or "").strip()[:80]
        return f"{login} via Tailscale" if login else "a Tailscale device"
    return client


def link_bases(urls: list[str], remote_url: str, *, lan: bool) -> tuple[list[str], bool, bool]:
    """Addresses for links a phone opens (share links, the doorbell's hook), best first, without the trailing slash;
    whether a phone can reach any; and whether the first one works away from home (Tailscale)."""
    outside = [u for u in urls if u and (urlsplit(u).hostname or "") not in LOOPBACK]
    inside = [u for u in urls if u and u not in outside]
    ordered = ([remote_url] if remote_url else []) + [u for u in outside + inside if u != remote_url]
    reachable = bool(remote_url) or (lan and bool(outside))
    return [u.rstrip("/") for u in ordered], reachable, bool(remote_url)


__all__ = ["FUNNEL_HEADER", "REASONS", "RemoteAccess", "RemoteInfo", "USER_HEADER", "link_bases", "parse_serve",
           "parse_status", "probe", "via_tailscale", "who"]
