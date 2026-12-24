"""The motor pack: the 6 x AA rechargeables that feed the wheels and (through the 5 V converter) the servos.

The base (firmware/base_controller) measures it: ``B`` answers with its volts, and while it is under the base's
``low_v`` (5.8 V) the base holds the wheels still and says ``LOWBAT`` every 5 s. Before this, the Pi dropped those
replies, so an empty pack looked like wheels that would not move and arms that crept (2026-12-06: the pack read
5.2 V a day after a full charge).

``MotorPack.check()`` (the motion controller calls it every ``motion.pack_check_seconds``) reads it and keeps:

* the level: ``ok``, ``low`` (under ``motion.pack_low_volts``: charge it soon) or ``empty`` (under
  ``motion.pack_empty_volts``, or the base said LOWBAT: the cells are flat, and running them lower harms them).
  A fall to a lower level needs two readings in a row (a wheel starting can pull the volts down for a moment), and a
  rise needs 0.3 V above the line (a rested pack creeps back up a little).
* a line in the log every ``LOG_EVERY_S`` and at every change of level: the pack's whole day, to see what used it.
* ``data/motor_pack.json``: the last reading and when. At the next start, the first reading is compared with it:
  the volts the pack lost while LittleBot was stopped (logged, and in ``status()["while_stopped"]``). A pack that
  sits switched off should lose almost nothing in a day; a lot means something drains it with the switch off (a
  wire before the switch, a short in the holder) or a cell is failing. A fresh charge settles by up to about
  0.4 V in its first hours: not a drain.
"""

from __future__ import annotations

import datetime as dt
import json
import logging
import time
from pathlib import Path
from typing import Any, Callable

log = logging.getLogger("littlebot.motion.pack")

LOG_EVERY_S = 600.0  # a reading in the log at least this often (10 minutes)
RISE_MARGIN_V = 0.3  # back up a level only this far above its line
STOPPED_MIN_S = 1800.0  # compare with the last run only after half an hour or more stopped
DRAIN_V = 0.3  # lost at least this while stopped: worth a warning
FRESH_V = 8.2  # a pack above this was just charged: it settles by up to SETTLE_V on its own
SETTLE_V = 0.4
LEVELS = ("empty", "low", "ok")


class MotorPack:
    """Reads the motor pack through ``read()`` (volts, or None: no reading) and ``lowbat()`` (the base said LOWBAT)."""

    def __init__(self, read: Callable[[], float | None], *, low_volts: float = 6.6, empty_volts: float = 6.0,
                 path: Path | None = None, lowbat: Callable[[], bool] = lambda: False,
                 now: Callable[[], float] = time.time) -> None:
        self._read = read
        self._lowbat = lowbat
        self._now = now
        self.low_volts = float(low_volts)
        self.empty_volts = float(empty_volts)
        self.path = path
        self.volts: float | None = None
        self.read_at: float | None = None
        self.level = "unknown"
        self._pending: str | None = None  # a lower level seen once: confirmed by the next reading
        self._logged_at = -1e18
        self._compared = False
        self._told_blind = False  # said once: the base says LOWBAT without a reading
        self.while_stopped: dict[str, Any] | None = None  # what the pack lost between the last run and this one

    # ------------------------------------------------------------------ reading
    def check(self) -> str | None:
        """Read the pack once. Returns the new level when it has just fallen to ``low`` or ``empty`` (to act on:
        say so, switch the motors off), else None."""
        try:
            v = self._read()
        except Exception:  # noqa: BLE001 - a reading is never worth an exception in the motion loop
            log.debug("motor pack: no reading", exc_info=True)
            v = None
        lowbat = False
        try:
            lowbat = bool(self._lowbat())
        except Exception:  # noqa: BLE001
            pass
        now = self._now()
        if v is None:
            if self.volts is not None:
                log.info("motor pack: no reading now (its switch is off, or the base lost it); last %.2f V", self.volts)
            self.volts, self.read_at = None, now
            # LOWBAT from a base that has no reading isn't believed: a base that can't measure the pack (the sense
            # wires, the board's VREF jumper) reads rubbish now and then, calls it low, and the motors were switched
            # off with the pack at over 8 V on a meter (the robot, 2026-12-07 and 12-08: "no reading (empty)").
            if lowbat and not self._told_blind:
                self._told_blind = True
                log.warning("motor pack: the base says LOWBAT but gives no voltage: it can't measure the pack "
                            "(check the two sense wires to the base, and its VREF jumper); not switching anything off")
            self.level, self._pending = "unknown", None
            return None
        else:
            self.volts, self.read_at = round(float(v), 2), now
            if not self._compared:
                self._compared = True
                self._compare_with_last_run(self.volts, now)
            self._save(self.volts, now)
        return self._update_level(self._raw_level(self.volts, lowbat), now)

    def _raw_level(self, v: float | None, lowbat: bool) -> str:
        if lowbat or (v is not None and v < self.empty_volts):
            return "empty"
        if v is not None and v < self.low_volts:
            return "low"
        return "ok"

    def _update_level(self, raw: str, now: float) -> str | None:
        old, new = self.level, self.level
        rank = LEVELS.index
        if old == "unknown" and (raw != "empty" or self._pending == "empty"):
            new = raw  # the first reading: as it is (empty switches the motors off: only on the second in a row)
        elif old == "unknown":
            self._pending = raw
        elif rank(raw) < rank(old):  # lower: only on the second reading in a row
            if self._pending is None:
                self._pending = raw
            else:
                new = LEVELS[max(rank(raw), rank(self._pending))]
        else:
            self._pending = None
            v = self.volts
            if rank(raw) > rank(old) and v is not None:  # higher: only clearly above the line
                if v >= self.low_volts + RISE_MARGIN_V:
                    new = "ok"
                elif old == "empty" and v >= self.empty_volts + RISE_MARGIN_V:
                    new = "low"
        if new == old:
            if now - self._logged_at >= LOG_EVERY_S and self.volts is not None:
                self._logged_at = now
                log.info("motor pack: %s (%s)", self._volts_text(), self.level)
            return None
        self._pending = None
        self.level = new
        self._logged_at = now
        text = f"motor pack: {self._volts_text()} ({new})"
        if new == "empty":
            log.warning("%s: the AA batteries are flat; recharge them (the base stops the wheels under 5.8 V)", text)
        elif new == "low":
            log.warning("%s: charge the AA batteries soon", text)
        else:
            log.info(text)
        fell = new != "ok" and (old == "unknown" or rank(new) < rank(old))
        return new if fell else None

    def _volts_text(self) -> str:
        return "no reading" if self.volts is None else f"{self.volts:.2f} V"

    # ------------------------------------------------------------------ between runs
    def _compare_with_last_run(self, v: float, now: float) -> None:
        last = self._load()
        if not last:
            return
        try:
            was, at = float(last["volts"]), float(last["at"])
        except (KeyError, TypeError, ValueError):
            return
        gap = now - at
        if gap < STOPPED_MIN_S:
            return
        lost = round(was - v, 2)
        hours = round(gap / 3600.0, 1)
        when = dt.datetime.fromtimestamp(at).strftime("%Y-%m-%d %H:%M")
        drained = lost >= DRAIN_V and not (was >= FRESH_V and lost <= SETTLE_V)
        self.while_stopped = {"from": was, "to": v, "hours": hours, "lost": lost, "since": when, "drained": drained}
        if lost <= -0.2:
            log.info("motor pack: %.2f V now, %.2f V at %s (%.1f h ago): it was charged in between", v, was, when, hours)
        elif drained:
            log.warning("motor pack: lost %.2f V while LittleBot was stopped: %.2f V at %s, %.2f V now (%.1f h). A pack "
                        "that sits switched off should lose almost nothing; something drains it (a wire before the "
                        "switch, a short in the holder) or a cell is failing", lost, was, when, v, hours)
        else:
            log.info("motor pack: held its charge while LittleBot was stopped: %.2f V at %s, %.2f V now (%.1f h)",
                     was, when, v, hours)

    def _load(self) -> dict[str, Any] | None:
        if self.path is None:
            return None
        try:
            last = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        return last if isinstance(last, dict) else None

    def _save(self, v: float, now: float) -> None:
        if self.path is None:
            return
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps({"volts": v, "at": round(now, 1)}), encoding="utf-8")
            tmp.replace(self.path)
        except OSError:
            log.debug("motor pack: the last reading couldn't be saved", exc_info=True)

    # ------------------------------------------------------------------ status
    def status(self) -> dict[str, Any]:
        return {"volts": self.volts, "level": self.level, "low_volts": self.low_volts,
                "empty_volts": self.empty_volts, "read_at": self.read_at, "while_stopped": self.while_stopped}


SAY = {
    "low": "My motor batteries are getting low. Please charge them soon.",
    "empty": "My motor batteries are empty, so I've switched my motors off. Please charge them.",
}

__all__ = ["MotorPack", "SAY"]
