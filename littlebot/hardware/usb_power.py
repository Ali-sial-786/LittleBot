"""The power of the Raspberry Pi 5's USB sockets: off in LittleBot's deep sleep, on again when it wakes up.

The speaker, the microphone, the camera and the screen hang on the Pi's four USB sockets and use a good part of what
LittleBot uses, also while nobody needs them (littlebot/app/deep_sleep.py).

* The sockets belong to two controllers inside the Pi (its RP1 chip), each with a hub for USB 2 and one for USB 3. All
  four sockets share one switch: the power goes once every port of all these hubs is off, and is back for all of them
  as soon as one is on (https://github.com/mvp/uhubctl, "Raspberry Pi 5").
* Linux has a switch for every port since 6.0: ``/sys/bus/usb/devices/usb1/1-0:1.0/usb1-port1/disable``. Writing 1
  disconnects what is plugged in there and switches the port off, 0 switches it on; reading says how it is. Only root
  may write it. LittleBot never becomes root: a udev rule (scripts/udev/littlebot-usb-power.rules, put in place by
  scripts/install_pi.sh) gives these files to LittleBot's own user.
* It leaves them alone when more than LittleBot's own devices would lose their power: a USB drive that is in use, or
  the network through a USB adapter (then nothing could wake LittleBot any more).

Everything here blocks for a moment (a device that is disconnected can take a second): not for the main loop.
"""

from __future__ import annotations

import logging
import os
import re
import time
from pathlib import Path
from typing import Callable

from littlebot.hardware.platform import is_pi5

log = logging.getLogger("littlebot.hardware.usb_power")

CONTROLLER = "xhci-hcd."  # in the path of the hubs of the Pi's own sockets (.../1f00200000.usb/xhci-hcd.0/usb1)
RULE_MISSING = "LittleBot isn't allowed to switch them yet: scripts/install_pi.sh sets that up"
BACK_S = 15.0  # what was plugged in is back this soon after the power is (a microphone with its own chip starts slowly)
SETTLE_S = 2.0  # then the desktop's sound server has to find it, too: LittleBot looks for its speaker only when it starts


class UsbPowerError(RuntimeError):
    """Why the sockets stay as they are, for people."""


class UsbPower:
    """``why_not()`` first, then ``off()``; ``restore()`` at every normal start."""

    def __init__(self, *, root: Path | str = "/", pi5: Callable[[], bool] = is_pi5,
                 sleep: Callable[[float], None] = time.sleep, clock: Callable[[], float] = time.monotonic) -> None:
        self._sys, self._proc, self._dev = Path(root) / "sys", Path(root) / "proc", Path(root) / "dev"
        self._pi5, self._sleep, self._clock = pi5, sleep, clock

    # ------------------------------------------------------------------ what there is
    def hubs(self) -> list[Path]:
        """The hubs behind the Pi's own sockets (a USB controller on a card in the PCIe slot isn't one)."""
        if not self._pi5():
            return []
        found = [p.resolve() for p in sorted((self._sys / "bus/usb/devices").glob("usb*"))]
        return [p for p in found if CONTROLLER in str(p)]

    def ports(self) -> list[Path]:
        """Every port's switch."""
        return [f for hub in self.hubs() for f in sorted(hub.glob("[0-9]*-0:1.0/usb*-port*/disable"))]

    def devices(self) -> list[str]:
        """What is plugged into the sockets, also behind a hub, and the drivers it has: "2886:0019 snd-usb-audio"."""
        hubs = self.hubs()
        out = []
        for p in sorted((self._sys / "bus/usb/devices").glob("*-*")):
            if re.fullmatch(r"\d+-[\d.]+", p.name) and self._below(p, hubs):
                maker, product = _read(p / "idVendor"), _read(p / "idProduct")
                if maker and product:
                    drivers = {d.resolve().name for d in p.resolve().glob(f"{p.name}:*/driver")}
                    out.append(" ".join([f"{maker}:{product}", *sorted(drivers)]))
        return sorted(out)

    def is_off(self) -> bool:
        """Whether the sockets have no power (False where they can't be switched)."""
        ports = self.ports()
        return bool(ports) and all(_read(f) == "1" for f in ports)

    # ------------------------------------------------------------------ may they be switched off?
    def why_not(self) -> str | None:
        """Why the sockets can't be switched off, or None."""
        if not self._pi5():
            return "only a Raspberry Pi 5 can switch its USB sockets off"
        ports = self.ports()
        if not ports:
            return "this system has no switch for them (Linux 6.0 or newer is needed)"
        if not all(os.access(f, os.W_OK) for f in ports):
            return RULE_MISSING
        hubs = self.hubs()
        if self._drives_in_use(hubs):
            return "a USB drive is in use"
        if any(self._below(p, hubs) for p in (self._sys / "class/net").glob("*")):
            return "the network goes through a USB adapter"
        return None

    def _drives_in_use(self, hubs: list[Path]) -> bool:
        """A drive on one of the sockets that is mounted, holds the swap file, or carries something that is."""
        used = {line.split()[0] for name in ("mounts", "swaps") for line in _read(self._proc / name).splitlines()
                if line.startswith("/dev/")}
        todo = [Path(os.path.realpath(self._dev / name.removeprefix("/dev/"))).name for name in used]
        seen: set[str] = set()
        while todo:
            name = todo.pop()
            if name in seen:
                continue
            seen.add(name)
            block = self._sys / "class/block" / name
            if self._below(block, hubs):
                return True
            todo += [p.name for p in (block / "slaves").glob("*")]  # an encrypted drive, an LVM volume, a RAID
        return False

    @staticmethod
    def _below(path: Path, hubs: list[Path]) -> bool:
        real = path.resolve()
        return any(hub in real.parents for hub in hubs)

    # ------------------------------------------------------------------ switching
    def off(self) -> list[str]:
        """Switch the sockets off; returns what was plugged in. UsbPowerError: they are as they were."""
        why = self.why_not()
        if why is not None:
            raise UsbPowerError(why)
        there = self.devices()
        try:
            for _ in range(3):  # (a USB 3 device whose port goes can turn up on the USB 2 side of the socket)
                for f in self.ports():
                    if _read(f) != "1":
                        f.write_text("1")
                if self.is_off():
                    log.info("USB sockets switched off (%s)", _count(there))
                    return there
                self._sleep(0.2)
            problem = "they didn't go off"
        except OSError as e:
            problem = e.strerror or str(e)
        self.on()
        raise UsbPowerError(f"it didn't work: {problem}")

    def on(self) -> bool:
        """Switch the sockets on; True when something was off and is on now."""
        did = False
        for f in self.ports():
            if _read(f) != "1":
                continue
            try:
                f.write_text("0")
                did = True
            except OSError as e:
                log.error("a USB socket couldn't be switched on (%s): %s", f.parent.name, e.strerror or e)
        if did:
            log.info("USB sockets switched on")
        return did

    def restore(self, devices: list[str] | tuple[str, ...] = (), wait_s: float = BACK_S) -> None:
        """The sockets have power when LittleBot starts, and what was plugged in (``devices``) is back with its drivers,
        or it has had ``wait_s`` for that."""
        self.on()
        if not devices or not self._pi5():
            return
        begun = self._clock()
        while missing := _missing(devices, self.devices()):
            if self._clock() - begun >= wait_s:
                log.warning("USB: %s not back %.0f s after the power", _count(missing), wait_s)
                break
            self._sleep(0.25)
        else:
            log.info("USB: everything is back (%s, %.1f s)", _count(devices), self._clock() - begun)
        self._sleep(SETTLE_S)


def _missing(wanted: list[str] | tuple[str, ...], there: list[str]) -> list[str]:
    left, out = list(there), []
    for d in wanted:
        if d in left:
            left.remove(d)
        else:
            out.append(d)
    return out


def _count(devices: list[str] | tuple[str, ...]) -> str:
    return f"{len(devices)} device{'' if len(devices) == 1 else 's'}: {', '.join(devices)}" if devices else "no devices"


def _read(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8", errors="replace").strip()
    except OSError:
        return ""
