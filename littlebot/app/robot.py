"""Composition root: builds every subsystem, wires them together, runs the lifecycle.

Subsystem packages expose ``create_service(ctx)``; this module creates them in
dependency order and stores them on the shared ``RobotContext``. A subsystem
that fails to build is logged and left as ``None`` (the robot keeps running
in a degraded mode) - except the face, which is required.
"""

from __future__ import annotations

import importlib
import logging
import threading
import time
from typing import Any, Callable

from littlebot import __version__
from littlebot.app import deep_sleep as naps
from littlebot.core import memory
from littlebot.core.config import LittleBotConfig
from littlebot.core.context import RobotContext, build_core_context
from littlebot.core.events import Topics
from littlebot.core.runtime import AsyncRuntime
from littlebot.core.service import Service
from littlebot.core.state import RobotState

log = logging.getLogger("littlebot.robot")

# Exit code asking the service manager to start LittleBot again (EX_TEMPFAIL).
RESTART_EXIT_CODE = 75

# (context attribute, module path) in start order. Later ones may use earlier ones.
SUBSYSTEMS: tuple[tuple[str, str], ...] = (
    ("face", "littlebot.face"),
    ("audio", "littlebot.audio"),
    ("vision", "littlebot.vision"),
    ("motion", "littlebot.motion"),
    ("media", "littlebot.media"),
    ("activities", "littlebot.activities"),
    ("games", "littlebot.games"),  # on-screen games: draws over the face, uses audio + activities
    ("screens", "littlebot.screens"),  # info cards over the face while the voice talks (a game wins)
    ("voices", "littlebot.voices"),  # the family's voices (opt-in): before live voice, which uses them
    ("browser", "littlebot.browser"),  # Google on the screen when a grown-up asks (one Chromium with the videos)
    ("mirror", "littlebot.mirror"),  # a phone's screen on LittleBot's screen when asked (AirPlay / scrcpy)
    ("nanit", "littlebot.nanit"),  # the Nanit baby camera on the screen when asked (an unofficial bridge + ffplay)
    ("homecams", "littlebot.homecams"),  # home cameras (RTSP: the garage's Eufy) on the screen when asked (ffplay)
    ("android", "littlebot.android"),  # Android (Waydroid) when asked, shut down once it isn't on the screen
    ("calls", "littlebot.calls"),  # video calls through WhatsApp Web, Chromium only while it is on the screen
    ("capture", "littlebot.capture"),  # photos and videos by voice, the gallery, sharing to a phone (uses vision)
    ("doorcam", "littlebot.doorcam"),  # the Aosu door camera: its app on a paired Android phone, mirrored (uses mirror)
    ("skills", "littlebot.skills"),  # tools for both voices (memory, reminders, lists, games ...): before them
    ("live", "littlebot.chatgpt"),
    ("assistant", "littlebot.assistant"),  # the fast voice pipeline (GPT-Live stays the fallback)
    ("wake", "littlebot.audio.wakeword"),  # after audio + live: it shares the mic and starts live voice
    ("power", "littlebot.power"),  # the battery monitor (quiet, "not fitted", on mains power); uses the rest when empty
    ("backup", "littlebot.core.backup"),  # a copy of the settings and the database every day
    ("night", "littlebot.core.night"),  # quieter and darker between two times of the day (off until a parent wants it)
    ("health", "littlebot.core.health"),  # is anything wrong with LittleBot itself? looks at all of the above
)


class LittleBot:
    """The whole robot. Thread-safe facade used by the dashboard and the display loop."""

    def __init__(self, ctx: RobotContext, *, runtime: AsyncRuntime | None = None) -> None:
        self.ctx = ctx
        self.runtime = runtime or ctx.runtime or AsyncRuntime()
        ctx.runtime = self.runtime
        ctx.extras["robot"] = self
        self.services: list[tuple[str, Any]] = []
        self.missing: dict[str, str] = {}  # parts that couldn't be built, and why
        self.dashboard: Any = None
        self.behaviours: Any = None
        self.shutdown_event = threading.Event()
        self.restart_requested = False
        self.poweroff_requested = False  # the battery is empty / too hot: switch the Pi off after the clean exit
        self.again = False  # start again in the same process after the clean exit (littlebot/app/restart.py)
        self.deep_sleep: naps.DeepSleep | None = None  # LittleBot is in deep sleep (littlebot/app/deep_sleep.py)
        self.sockets: naps.Sockets | None = None  # the USB sockets then
        self._going: str | None = None  # "falling_asleep" / "waking": on its way into deep sleep, or out of it
        self._started = False
        self._stopped = False
        self.started_at = time.time()
        self.stall_watch: Any = None
        self.watchdog: Any = None
        self.face_alive_at: float | None = None  # the face's loop ran then (None: no window, or it waits for the screen)

    # ------------------------------------------------------------------ build
    @classmethod
    def create(cls, config: LittleBotConfig, *, db_path: str | None = None,
               deep_sleep: naps.DeepSleep | None = None) -> "LittleBot":
        ctx = build_core_context(config, db_path=db_path)
        bot = cls(ctx)
        bot.deep_sleep = deep_sleep
        bot.build_subsystems(None if deep_sleep is None else set(naps.PARTS))
        return bot

    def build_subsystems(self, only: set[str] | None = None) -> None:
        for attr, module_path in SUBSYSTEMS:
            if only is not None and attr not in only:
                continue
            if getattr(self.ctx, attr) is not None:  # pre-injected (tests)
                self.services.append((attr, getattr(self.ctx, attr)))
                continue
            factory = _load_factory(module_path)
            if factory is None:
                if attr == "face":
                    raise RuntimeError("face subsystem is required but could not be loaded")
                self.missing[attr] = "can't be loaded"
                continue
            try:
                svc = factory(self.ctx)
            except Exception:  # noqa: BLE001 - degrade instead of crashing
                if attr == "face":
                    raise
                log.exception("failed to build %s subsystem; continuing without it", attr)
                self.missing[attr] = "can't be built"
                self.ctx.bus.publish(Topics.SYSTEM_ERROR, {"module": attr, "error": "build failed", "recoverable": True})
                continue
            setattr(self.ctx, attr, svc)
            self.services.append((attr, svc))
        # Glue behaviours (state -> face, idle -> sleep, vision -> gaze ...)
        if self.deep_sleep is None:
            try:
                from littlebot.app.behaviours import Behaviours

                self.behaviours = Behaviours(self.ctx)
            except Exception:  # noqa: BLE001
                log.exception("behaviour glue unavailable")
        if self.ctx.config.dashboard.enabled and (only is None or "dashboard" in only):
            factory = _load_factory("littlebot.dashboard")
            try:
                self.dashboard = factory(self.ctx) if factory is not None else None
            except Exception:  # noqa: BLE001
                log.exception("failed to build dashboard; continuing without it")
            if self.dashboard is None:
                self.missing["dashboard"] = "can't be built"

    # -------------------------------------------------------------- lifecycle
    def start(self) -> None:
        if self._started:
            return
        self.runtime.start()
        try:
            from littlebot.core import watchdog
            from littlebot.core.stall_watch import StallWatch

            self.watchdog = watchdog.of(self)  # and systemd starts it again when it doesn't recover
            # logs when the robot stops responding, and why
            self.stall_watch = StallWatch(self.runtime, on_alive=self.watchdog.alive)
            self.stall_watch.start()
        except Exception:  # noqa: BLE001 - only a diagnostic
            log.exception("stall watch unavailable")
        self.runtime.run(self._start_async(), timeout=60)
        self._started = True
        if self.watchdog is not None:
            self.watchdog.start()
        self.ctx.bus.publish(Topics.SYSTEM_STARTED, {"mode": self.ctx.config.mode.value, "version": __version__})
        log.info("LittleBot %s started in %s mode", __version__, self.ctx.config.mode.value)
        if self.deep_sleep is not None:
            self._rest()
            return
        ram = memory.total_mb()
        log.info("memory: %s RAM, %s (system.memory: %s)", f"{ram / 1024:.1f} GB" if ram else "unknown",
                 "keeping more loaded" if memory.roomy_for(self.ctx) else "saving memory",
                 self.ctx.config.system.memory)

    def _rest(self) -> None:
        """In deep sleep: only the dashboard can end it, so it has to be there. Then the USB sockets go off."""
        if not self._dashboard_runs():
            log.error("deep sleep without the dashboard would have no end: LittleBot wakes up")
            self.request_wake()
            return
        log.info("in deep sleep: only the dashboard and the battery's monitor run; wake LittleBot up on the dashboard")
        self.ctx.state.transition(RobotState.SLEEPING, "deep sleep", force=True)
        assert self.deep_sleep is not None
        self.sockets = naps.Sockets(self.deep_sleep, self.ctx.config.data_path,
                                    allowed=self.ctx.config.power.deep_sleep_usb_off and not self._battery_on_usb())
        self.sockets.begin()

    def _battery_on_usb(self) -> bool:
        """The battery's monitor is plugged into a USB socket: without it nobody would notice an empty battery."""
        return (_safe_status(self.ctx.power) if self.ctx.power is not None else {}).get("kind") == "serial"

    def _dashboard_runs(self) -> bool:
        health = getattr(self.dashboard, "health", None)
        return callable(health) and health().get("status") == "running"

    async def _start_async(self) -> None:
        targets = [(n, s) for n, s in self.services] + ([("dashboard", self.dashboard)] if self.dashboard else [])
        if self.behaviours is not None:
            targets.append(("behaviours", self.behaviours))
        for name, svc in targets:
            start = getattr(svc, "start", None)
            if start is None:
                continue
            try:
                await start()
            except Exception:  # noqa: BLE001
                log.exception("%s failed to start; continuing degraded", name)
                if isinstance(svc, Service):
                    from littlebot.core.service import ServiceStatus

                    svc.set_status(ServiceStatus.FAILED, "start failed")

    def shutdown(self, reason: str = "shutdown") -> None:
        if self._stopped:
            return
        self._stopped = True
        log.info("shutting down (%s)", reason)
        self.ctx.bus.publish(Topics.SYSTEM_SHUTDOWN, {"reason": reason})
        self.shutdown_event.set()
        if self.watchdog is not None:
            self.watchdog.stop(again=self.again)
        if self.sockets is not None and not self.poweroff_requested:
            self.sockets.end()
        if self.stall_watch is not None:
            self.stall_watch.stop()
        if self.runtime.running:
            try:
                self.runtime.run(self._stop_async(), timeout=15)
            except Exception:  # noqa: BLE001
                log.exception("error while stopping services")
            self.runtime.stop()
        self.ctx.db.close()
        log.info("shutdown complete")

    async def _stop_async(self) -> None:
        # Make the robot physically safe first.
        if self.ctx.motion is not None:
            try:
                self.ctx.motion.emergency_stop("shutdown")
            except Exception:  # noqa: BLE001
                log.exception("motion stop failed")
        targets: list[tuple[str, Any]] = []
        if self.behaviours is not None:
            targets.append(("behaviours", self.behaviours))
        if self.dashboard is not None:
            targets.append(("dashboard", self.dashboard))
        targets += list(reversed(self.services))
        for name, svc in targets:
            stop = getattr(svc, "stop", None)
            if stop is None:
                continue
            try:
                import asyncio

                await asyncio.wait_for(stop(), timeout=5)
            except Exception:  # noqa: BLE001
                log.exception("%s failed to stop cleanly", name)

    def request_shutdown(self, reason: str = "requested", *, restart: bool = False) -> None:
        """Ask the main loop to exit (safe from any thread, including the dashboard).

        ``restart=True`` makes the process exit with RESTART_EXIT_CODE so a service manager
        (systemd ``Restart=on-failure``) starts it again; a plain shutdown exits 0 and stays down.
        """
        log.info("%s requested: %s", "restart" if restart else "shutdown", reason)
        self.restart_requested = self.restart_requested or restart
        self.again = False
        self.shutdown_event.set()

    def request_poweroff(self, reason: str) -> None:
        """Exit cleanly, then switch the Raspberry Pi off (``littlebot.app.main`` runs the power-off once every
        subsystem has stopped and the database is closed). Used by the battery (littlebot/power) only when
        ``power.allow_poweroff`` allows it; safe from any thread."""
        log.critical("power-off requested: %s", reason)
        self.poweroff_requested = True
        self.restart_requested = False
        self.request_shutdown(reason)

    # ------------------------------------------------------------ deep sleep (littlebot/app/deep_sleep.py)
    def why_no_deep_sleep(self) -> str | None:
        """Why LittleBot can't go into deep sleep now, or None."""
        if self.deep_sleep is not None:
            return "LittleBot is in deep sleep already."
        if self.shutdown_event.is_set():
            return "LittleBot is shutting down or starting again right now."
        if not self._dashboard_runs():
            return "Only the dashboard can wake LittleBot up again, and it isn't running."
        return None

    @property
    def can_deep_sleep(self) -> bool:
        return self.why_no_deep_sleep() is None

    def request_deep_sleep(self, reason: str, *, why: str = naps.BY_PARENT) -> bool:
        """Go into deep sleep: LittleBot ends and starts again as the little that is left of it then. Safe from any
        thread. False: it can't."""
        if (no := self.why_no_deep_sleep()) is not None:
            log.warning("no deep sleep (%s): %s", reason, no)
            return False
        power = _safe_status(self.ctx.power) if self.ctx.power is not None else {}
        note = naps.DeepSleep(since=time.time(), why=why, boot=naps.boot_id(), percent=power.get("percent"),
                              watts=power.get("uses_watts"))
        try:
            note.write(self.ctx.config.data_path)
        except OSError as e:
            log.error("no deep sleep (%s): LittleBot can't write to its data folder: %s", reason, e)
            return False
        log.info("going into deep sleep: %s", reason)
        self._going, self.again = "falling_asleep", True
        self.shutdown_event.set()
        return True

    def request_wake(self) -> bool:
        """Out of deep sleep: LittleBot starts again as a whole. Safe from any thread. False: it isn't in deep sleep."""
        note = self.deep_sleep
        if note is None or self.shutdown_event.is_set():
            return False
        log.info("waking up from deep sleep")
        note.waking = True
        try:
            note.write(self.ctx.config.data_path)
        except OSError:  # (the card is full or read-only: without the note it starts normally too)
            naps.forget(self.ctx.config.data_path)
        self._going, self.again = "waking", True
        self.shutdown_event.set()
        return True

    def deep_sleep_view(self) -> dict[str, Any] | None:
        """For the dashboard; None: LittleBot is awake (it may still be in its ordinary sleep)."""
        if self.deep_sleep is None:
            return None if self._going is None else {"state": self._going}
        return naps.view(self.deep_sleep, self.sockets, self._going or "asleep")

    # ------------------------------------------------------------ parent ops
    async def stop_all(self, source: str = "parent") -> dict[str, Any]:
        """The big STOP button: halt activity, media, speech, listening and motion."""
        ctx = self.ctx
        ctx.bus.publish(Topics.STOP_ALL, {"source": source})
        if ctx.motion is not None:
            ctx.motion.cancel()
        if ctx.audio is not None:
            ctx.audio.stop_output()
        if ctx.activities is not None:
            await _safe(ctx.activities.stop("parent stop"))
        if ctx.media is not None:
            await _safe(ctx.media.stop("stopped"))
        ctx.arbiter.preempt_all(by=source)
        ctx.state.transition(RobotState.IDLE, f"stop all ({source})", force=True)
        if ctx.face is not None:
            ctx.face.open_eyes()
            ctx.face.set_expression("neutral")
        return self.status()

    def sleep(self, source: str = "parent") -> bool:
        ok = self.ctx.state.transition(RobotState.SLEEPING, f"sleep ({source})")
        return ok

    def wake(self, source: str = "parent") -> bool:
        if self.ctx.state.state in (RobotState.SLEEPING, RobotState.ERROR):
            return self.ctx.state.transition(RobotState.IDLE, f"wake ({source})")
        return True

    def status(self) -> dict[str, Any]:
        ctx = self.ctx
        out: dict[str, Any] = {
            "name": ctx.config.robot_name,
            "version": __version__,
            "mode": ctx.config.mode.value,
            "state": ctx.state.snapshot(),
            "leases": ctx.arbiter.snapshot(),
            "privacy": ctx.privacy.snapshot(),
            "system": _safe_status(ctx.monitor),
            "age_months": ctx.settings.child_age_months(),
            "age_group": ctx.age_policy().group,
            "deep_sleep": self.deep_sleep_view(),
        }
        for attr, _ in SUBSYSTEMS:
            svc = getattr(ctx, attr)
            out[attr] = _safe_status(svc) if svc is not None else {"status": "unavailable"}
        out["services"] = self._parts()
        return out

    def _parts(self) -> dict[str, dict[str, Any]]:
        """How every part of LittleBot is, those that aren't there included."""
        there = [*self.services, *([("dashboard", self.dashboard)] if self.dashboard is not None else [])]
        return {name: {"name": name, "status": "failed", "detail": why} for name, why in self.missing.items()} | {
            name: svc.health() if isinstance(svc, Service) else {"name": name, "status": "running"} for name, svc in there}

    def broken(self) -> list[str]:
        """The parts that aren't there or didn't start, by name (scripts/update.py tries a new version out)."""
        return sorted(name for name, part in self._parts().items() if part.get("status") == "failed")


def _load_factory(module_path: str) -> Callable[[RobotContext], Any] | None:
    try:
        module = importlib.import_module(module_path)
    except Exception:  # noqa: BLE001
        log.exception("could not import %s", module_path)
        return None
    factory = getattr(module, "create_service", None)
    if factory is None:
        log.warning("%s has no create_service(); subsystem not available yet", module_path)
    return factory


def _safe_status(svc: Any) -> dict[str, Any]:
    try:
        return svc.status()
    except Exception as e:  # noqa: BLE001
        log.debug("status() failed for %r", svc, exc_info=True)
        return {"status": "error", "detail": str(e)}


async def _safe(coro: Any) -> None:
    try:
        await coro
    except Exception:  # noqa: BLE001
        log.exception("stop step failed")
