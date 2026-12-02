"""Apple's Find My, for "find my phone": the real "Play Sound", which rings an iPhone at full volume even when it
is on silent (littlebot/skills/find_phone.py uses this; docs/FIND_PHONE.md).

Apple has no public API for it. This uses ``pyicloud`` (the maintained fork on PyPI, the library Home Assistant's
iCloud integration uses), which signs in to iCloud the way icloud.com does. ``pip install -e '.[findmy]'``.

What is kept on the robot, in ``data/icloud/`` (only the robot's user can read it):

* ``account``: the Apple ID (an e-mail address);
* the session Apple gave after the sign-in with the two-factor code (pyicloud's cookie files). It is as good as
  being signed in to icloud.com, so it is kept like a key: never logged, never shown, never sent anywhere but
  to Apple. **The password is never kept**: ``scripts/setup_find_my.py`` asks for it, signs in and forgets it.

Apple ends such a session after a while (about two months). Then ringing says so and the owner runs the script
again. Family Sharing: the account's Find My also lists the family's devices, so one sign-in can ring them all.

Only names and kinds of devices leave this module ("Ali's iPhone", "iPhone"): never a location.
"""

from __future__ import annotations

import asyncio
import contextlib
import dataclasses
import logging
import shutil
import threading
from pathlib import Path
from typing import Any, Callable

log = logging.getLogger("littlebot.skills.find_my_apple")

FOLDER = "icloud"
ACCOUNT_FILE = "account"
DEVICES_FRESH_S = 120.0  # the device list is asked again after this long
TIMEOUT_S = 25.0
ONLINE = "200"  # Find My's deviceStatus of a device it can reach now
MESSAGE = "LittleBot is ringing this phone"


class AppleUnavailable(Exception):
    """Find My can't be used now. ``reason``: not_installed | not_set_up | signed_out | no_devices | failed."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


@dataclasses.dataclass(frozen=True)
class AppleDevice:
    id: str
    name: str  # "Ali's iPhone"
    kind: str  # "iPhone" | "iPad" | "Watch" | "Mac" ... (Find My's deviceClass)
    model: str = ""  # "iPhone 15 Pro"
    online: bool = True
    can_ring: bool = True


def folder(ctx: Any) -> Path:
    return Path(ctx.extras.get("icloud_dir") or Path(ctx.config.data_path) / FOLDER)


def _private_dir(path: Path) -> None:
    import os  # noqa: PLC0415

    path.mkdir(parents=True, exist_ok=True)
    with contextlib.suppress(OSError):
        os.chmod(path, 0o700)


def save_account(path: Path, apple_id: str) -> None:
    from littlebot.core.keys import write_private  # noqa: PLC0415

    _private_dir(path)
    write_private(path, ACCOUNT_FILE, apple_id.strip())


def read_account(path: Path) -> str:
    try:
        return (path / ACCOUNT_FILE).read_text(encoding="utf-8").strip().splitlines()[0].strip()
    except (OSError, IndexError, UnicodeDecodeError):
        return ""


def sign_out(path: Path) -> bool:
    """Forget the Apple ID and its session (the folder goes). True when there was one."""
    had = path.is_dir()
    shutil.rmtree(path, ignore_errors=True)
    return had


def make_service(apple_id: str, path: Path, password: str | None = None) -> Any:
    """pyicloud's service for ``apple_id`` with its session in ``path``. Without ``password`` only a session kept
    from an earlier sign-in is used (no sign-in is tried: ``AppleUnavailable("signed_out")`` when it ended)."""
    try:
        from pyicloud import PyiCloudService  # noqa: PLC0415
    except ImportError:
        raise AppleUnavailable("not_installed") from None
    _private_dir(path)
    # refresh_interval=None: no background thread asking Apple every few minutes; with_family: the family's too
    api = PyiCloudService(apple_id, password=password, cookie_directory=str(path), with_family=True,
                          refresh_interval=None, authenticate=password is not None)
    if password is None:
        try:
            api.authenticate()
        except Exception:  # noqa: BLE001 - no kept session and no password to sign in with
            raise AppleUnavailable("signed_out") from None
        if api.requires_2fa or api.requires_2sa or not api.is_trusted_session:
            raise AppleUnavailable("signed_out")
    return api


def read_devices(api: Any) -> list[AppleDevice]:
    """The account's devices (and the family's), as Find My lists them now."""
    out = []
    for d in api.devices:
        data = dict(getattr(d, "data", None) or {})
        features = data.get("features") or {}
        out.append(AppleDevice(id=str(data.get("id") or ""), name=str(data.get("name") or ""),
                               kind=str(data.get("deviceClass") or ""),
                               model=str(data.get("deviceDisplayName") or ""),
                               online=str(data.get("deviceStatus") or ONLINE) == ONLINE,
                               can_ring=bool(features.get("SND", True))))
    return [d for d in out if d.id]


class AppleFindMy:
    """One per robot (the find-phone skill's). pyicloud blocks (``requests``): every call runs in a worker
    thread, one at a time."""

    def __init__(self, ctx: Any, *, service: Callable[[str, Path], Any] | None = None,
                 now: Callable[[], float] | None = None) -> None:
        import time  # noqa: PLC0415

        self.ctx = ctx
        self._make = service or make_service
        self._now = now or time.monotonic
        self._api: Any = None
        self._lock = threading.Lock()
        self._devices: list[AppleDevice] = []
        self._devices_at: float | None = None
        self.last_error: str | None = None

    def folder(self) -> Path:
        return folder(self.ctx)

    def account(self) -> str:
        return read_account(self.folder())

    def set_up(self) -> bool:
        return bool(self.account())

    def blocked_reason(self) -> str | None:
        if not self.set_up():
            return "not_set_up"
        if self.ctx.config.is_offline:
            return "offline"
        if not self.ctx.privacy.cloud_enabled:
            return "cloud_off"
        return None

    def forget(self) -> None:
        """Drop the signed-in service kept in memory (the sign-in changed, or it failed)."""
        self._api, self._devices, self._devices_at = None, [], None

    # ------------------------------------------------------------ blocking (worker thread)
    def _service(self) -> Any:
        if self._api is None:
            account = self.account()
            if not account:
                raise AppleUnavailable("not_set_up")
            self._api = self._make(account, self.folder())
        return self._api

    def _list_now(self, fresh: bool) -> list[AppleDevice]:
        with self._lock:
            if not fresh and self._devices_at is not None and self._now() - self._devices_at < DEVICES_FRESH_S:
                return list(self._devices)
            api = self._service()
            if self._devices_at is not None:  # (the first read of api.devices asks Apple itself)
                api.devices.refresh(locate=False)
            self._devices, self._devices_at = read_devices(api), self._now()
            return list(self._devices)

    def _ring_now(self, device_id: str, message: str) -> None:
        with self._lock:
            device = self._service().devices[device_id]
            device.play_sound(subject=message)

    # ------------------------------------------------------------ async
    async def _run(self, fn: Callable[..., Any], *args: Any) -> Any:
        try:
            out = await asyncio.wait_for(asyncio.to_thread(fn, *args), TIMEOUT_S)
        except asyncio.CancelledError:
            raise
        except AppleUnavailable as e:
            self.last_error = e.reason
            if e.reason == "signed_out":
                self.forget()
                log.warning("find my (Apple): the sign-in has ended; run scripts/setup_find_my.py again")
            raise
        except Exception as e:  # noqa: BLE001 - pyicloud's own errors, the network, a timeout
            self.forget()
            name = type(e).__name__
            reason = "no_devices" if "NoDevices" in name else "signed_out" if "2FA" in name or "Login" in name \
                or "AuthRequired" in name else "failed"
            self.last_error = reason
            log.warning("find my (Apple): %s (%s)", reason, name)  # (never the message: it may name the account)
            raise AppleUnavailable(reason) from None
        self.last_error = None
        return out

    async def devices(self, *, fresh: bool = False) -> list[AppleDevice]:
        return await self._run(self._list_now, fresh)

    async def ring(self, device: AppleDevice, message: str = MESSAGE) -> None:
        """Play Find My's sound on ``device`` (it rings when it is next online if it isn't now)."""
        await self._run(self._ring_now, device.id, message[:60])
        log.info("find my (Apple): asked a device to ring (%s)", device.kind or "device")

    def status(self) -> dict[str, Any]:
        return {"set_up": self.set_up(), "last_error": self.last_error, "devices": len(self._devices)}


__all__ = ["AppleDevice", "AppleFindMy", "AppleUnavailable", "folder", "make_service", "read_account",
           "read_devices", "save_account", "sign_out"]
