"""Deep sleep: everything is off but the dashboard, and the dashboard wakes LittleBot up again, from anywhere.

Asked for on the dashboard ("Deep sleep"), for the times when nobody needs LittleBot and the battery should last, or
get full with a charger that is too weak for a LittleBot that is awake (littlebot/power/battery.py). LittleBot also does
it by itself when its battery is empty although such a charger is plugged in (littlebot/power/service.py).

* LittleBot ends and starts again at once in the same process (littlebot/app/restart.py), now with two parts only: the
  dashboard and the battery. No ears, no voice, no camera, no face, no reminders, no doorbell.
* Then the USB sockets go off: the speaker, the microphone, the camera, and the screen where it gets its power from
  there (littlebot/hardware/usb_power.py). Where that isn't possible the screen is just black.
* What stays on is the Raspberry Pi itself with its network. It has to: a Pi 5 that is switched off can't be woken over
  the network, by nobody and nothing but its own button.

``data/deep_sleep.json`` says that LittleBot is in deep sleep. It is there as long as the parent didn't wake it, so it
also starts in deep sleep after a crash or an update. Switching the Raspberry Pi off and on wakes LittleBot (the note is
from before that), and so does a deep sleep that fails again and again: a LittleBot that nobody can reach is of no use.
"""

from __future__ import annotations

import json
import logging
import os
import threading
import time
from dataclasses import asdict, dataclass, field, fields
from pathlib import Path
from typing import Any, Callable

from littlebot.hardware.usb_power import UsbPower, UsbPowerError

log = logging.getLogger("littlebot.deep_sleep")

FILE = "deep_sleep.json"
PARTS = frozenset({"power", "dashboard"})
OFTEN, WITHIN_S = 3, 600.0  # started in deep sleep more often than this in this time: something is wrong with it
BY_PARENT, BY_BATTERY = "parent", "battery"  # why it is in deep sleep


@dataclass
class DeepSleep:
    """The note in ``data/deep_sleep.json``."""

    since: float  # (time.time())
    why: str = BY_PARENT
    boot: str = ""  # the Raspberry Pi has been on without a break since then
    percent: int | None = None  # the battery, and what LittleBot used, before it
    watts: float | None = None
    waking: bool = False  # the parent woke it up: the next start is a normal one
    devices: list[str] = field(default_factory=list)  # what was plugged into the USB sockets
    starts: list[float] = field(default_factory=list)  # when it started in deep sleep (time.monotonic())

    def write(self, folder: Path) -> None:
        to = folder / FILE
        part = to.with_suffix(".part")
        folder.mkdir(parents=True, exist_ok=True)
        with open(part, "w", encoding="utf-8") as f:
            json.dump(asdict(self), f)
            f.flush()
            os.fsync(f.fileno())
        os.replace(part, to)

    @classmethod
    def read(cls, folder: Path) -> DeepSleep | None:
        try:
            data = json.loads((folder / FILE).read_text(encoding="utf-8"))
            note = cls(**{f.name: data[f.name] for f in fields(cls) if f.name in data})
            note.since, note.boot = float(note.since), str(note.boot)
            note.devices, note.starts = [str(x) for x in note.devices], [float(x) for x in note.starts]
            return note
        except FileNotFoundError:
            return None
        except (OSError, ValueError, TypeError, AttributeError) as e:
            log.warning("the note about LittleBot's deep sleep can't be read, so it is awake: %s", e)
            return None


def boot_id() -> str:
    """Another one every time the Raspberry Pi is switched on."""
    try:
        return Path("/proc/sys/kernel/random/boot_id").read_text().strip()
    except OSError:
        return ""


def at_start(folder: Path, *, usb: UsbPower | None = None, boot: Callable[[], str] = boot_id,
             now: Callable[[], float] = time.monotonic) -> DeepSleep | None:
    """How LittleBot is to start: in deep sleep (the note), or normally (None; then the USB sockets have power, and what
    is plugged in there is back)."""
    usb = usb or UsbPower()
    note = DeepSleep.read(folder)
    if note is not None and not note.waking:
        note.starts = [t for t in note.starts if 0 <= now() - t < WITHIN_S] + [now()]
        if note.boot != boot():
            log.info("the Raspberry Pi was switched off and on, so LittleBot is awake again")
        elif len(note.starts) > OFTEN:
            log.error("LittleBot started %d times in deep sleep within %.0f minutes: it wakes up now", len(note.starts),
                      WITHIN_S / 60)
        else:
            try:
                note.write(folder)
                return note
            except OSError as e:
                log.error("LittleBot can't write to %s (%s), so it doesn't stay in deep sleep", folder, e)
    usb.restore(note.devices if note is not None else ())
    forget(folder)
    return None


def forget(folder: Path) -> None:
    try:
        (folder / FILE).unlink(missing_ok=True)
    except OSError as e:
        log.error("the note about LittleBot's deep sleep can't be deleted: %s", e)


class Sockets:
    """The USB sockets while LittleBot is in deep sleep: off (on a thread of their own), and on again for waking up."""

    def __init__(self, note: DeepSleep, folder: Path, *, usb: UsbPower | None = None, allowed: bool = True) -> None:
        self._note, self._folder, self._usb, self._allowed = note, folder, usb or UsbPower(), allowed
        self._lock = threading.Lock()
        self._over = False
        self.off = False
        self.why_on: str | None = None  # why they have power all the same

    def begin(self) -> None:
        threading.Thread(target=self.switch_off, name="usb-sockets", daemon=True).start()

    def switch_off(self) -> None:
        with self._lock:
            if self._over:
                return
            if not self._allowed:
                self.why_on = "switched off in LittleBot's settings (power.deep_sleep_usb_off)"
                return
            try:
                if not self._usb.is_off():  # (they are when it starts in deep sleep once more, after a crash)
                    there = self._usb.off()
                    self._note.devices = there or self._note.devices
                    self._note.write(self._folder)
                self.off = True
            except UsbPowerError as e:
                self.why_on = str(e)
                log.info("the USB sockets keep their power: %s", e)
            except OSError as e:
                self.off = True
                log.warning("what was plugged in couldn't be noted: %s", e)

    def end(self) -> None:
        """LittleBot ends or wakes up: they have power again. (Harmless when they have.)"""
        with self._lock:
            self._over = True
            if self.off:
                self._usb.on()
                self.off = False


def view(note: DeepSleep, sockets: Sockets | None, state: str) -> dict[str, Any]:
    """For the dashboard."""
    return {"state": state, "since": note.since, "why": note.why, "percent_before": note.percent,
            "watts_before": note.watts, "usb_off": bool(sockets and sockets.off),
            "usb_why_on": sockets.why_on if sockets else None}
