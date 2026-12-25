"""DoorCameraService: the Aosu doorbell / camera's live view on LittleBot's screen, through the phone with the Aosu app.

Public API (``ctx.doorcam``; used by the voice's tools, littlebot/skills/doorcam.py, the dashboard and door alerts)::

    await doorcam.show(camera=None, *, source="voice") -> {"ok", "camera", "state", "opened", "error", "detail",
                                                           "already"}
        the camera by name (else ``door_camera.camera``, else the app as it opens). "opened": "camera" (its name was
        tapped), "taps" (the config's taps), "app" (the app's start screen) or "as_it_was" (Aosu was in front)
    await doorcam.close(reason) -> bool        the view off, the phone put back (True if it was on)
    doorcam.close_view(reason) -> bool         the same from any thread or a bus callback (doesn't wait)
    doorcam.keep_open(source) -> bool          a view on the screen stays longer (asked for again)
    doorcam.change(values) -> str              the parent's settings (enabled, auto, auto_events, phone, camera)
    doorcam.status(), doorcam.check(), doorcam.offered(), doorcam.active

Error codes: "unavailable" (the config switch, no mirroring, no screen), "disabled" (the parent's switch),
"mirror_off" (phone mirroring's switch), "not_installed" (adb / scrcpy), "not_paired", "not_ready" (an error state),
"no_phone", "locked", "no_app", "phone_in_use" (only when it opens by itself), "busy", "failed". ``ERRORS`` has the
words. Asked for while LittleBot sleeps, it wakes up for it; by itself it stays closed then ("asleep", below).

Why a phone
-----------
Aosu has no stream anything else can read: no RTSP, ONVIF or local API (Aosu's own staff, January 2026: the video is
"accessible only through the encrypted aosu App or your local aosuBase"), no Home Assistant integration, and no
community project that reads it. Its app is the one place the live view plays, so LittleBot opens it on a paired
Android phone and shows that phone's screen (phone mirroring's Android path: adb over Wi-Fi and scrcpy,
littlebot/mirror). The video never passes through anything new: Aosu's app to the phone, scrcpy to the robot.

Opening it (littlebot/doorcam/phone.py has the commands)
--------------------------------------------------------
1. ``mirror.find_phone(door_camera.phone)``: the paired phone with the app (only that one, when it is set).
2. Asleep: woken. Locked: ``wm dismiss-keyguard`` (only opens a lock screen with no PIN, pattern or fingerprint);
   still locked: "locked" and the phone goes back to sleep. Aosu in front already (its doorbell "call" over the lock
   screen, someone watching it): shown as it is, nothing opened or tapped.
3. The app's start screen (``monkey -p com.glazero.android``), its screen mirrored at once (so LittleBot only ever
   shows the app), then after ``door_camera.app_start_seconds`` the camera's name is looked for on it
   (``uiautomator dump``) and tapped; no name found: ``door_camera.taps``, else the start screen stays.
4. Closing: the mirroring stops; if LittleBot opened the app, the phone goes back to what it showed (the app that
   was in front, else HOME); if LittleBot woke it, back to sleep. The app is never force-stopped (Android holds back
   a force-stopped app's notifications until it is opened again, and the door alerts come from them).

It closes after ``door_camera.auto_seconds`` (opened by a door alert) or ``door_camera.max_minutes`` (asked for), and
whenever the mirroring stops (STOP ALL, sleep, a video, game or activity, the screen taken, the phone gone,
"stop mirroring", the parent's switches).

By itself
---------
A door alert (``doorbell.event``, littlebot/skills/doorbell.py) opens it when the parent's switch and
``door_camera.auto`` are on, its kind is in ``door_camera.auto_events``, the alert was said out loud (so the quiet
hours, sleep and the alert switches count), nobody is talking to LittleBot, nothing more important has the screen
(a video, game, activity, the browser, mirroring, the baby camera) and nobody is using the phone. Another alert while
it shows keeps it open longer.

Logs: one INFO line per open, per close and per door alert that didn't open it (why); never what the phone prints.
Bus: ``door_camera.started`` {camera, source}, ``door_camera.showing`` {camera, opened}, ``door_camera.stopped``
{camera, reason, code}.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import re
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from littlebot.core.arbiter import Priority, Resource
from littlebot.core.events import Event, Subscription, Topics
from littlebot.core.service import Service, ServiceStatus
from littlebot.core.state import RobotState
from littlebot.doorcam import phone as P

log = logging.getLogger("littlebot.doorcam")

LABEL = "door camera"  # its mirroring sessions' label (littlebot/mirror)
STARTED = "door_camera.started"  # {camera, source}
SHOWING = "door_camera.showing"  # {camera, opened}
STOPPED = "door_camera.stopped"  # {camera, reason, code}
DOOR_EVENT = "doorbell.event"  # littlebot.skills.doorbell.EVENT {kind, camera, said}
MIRROR_STOPPED = "mirror.stopped"  # littlebot.mirror.service.STOPPED
KINDS = ("doorbell", "person", "package", "motion", "vehicle", "animal", "other")  # littlebot.skills.doorbell.KINDS
SOURCES = ("voice", "dashboard", "screen", "auto")  # screen: the settings on LittleBot's screen
ADB_S = 8.0
UI_S = 15.0  # uiautomator dump takes a few seconds
SETTLE_S = 0.6  # after waking or unlocking, before asking the phone again
RETRY_S = 2.0  # no camera's name on the app's screen yet: looked for once more after this long
TAP_GAP_S = 0.8  # between the config's taps
FINISH_WAIT_S = 5.0  # close() waits at most this long for the phone to be put back
MAX_NAME = 40
_CLOSE_STATES = {RobotState.SLEEPING.value, RobotState.ERROR.value}

ERRORS = {
    "unavailable": "The door camera view isn't available on this robot.",
    "disabled": "The door camera is switched off on the dashboard (Assistant page, Door camera).",
    "mirror_off": "Phone mirroring is switched off on the dashboard, and the door camera uses it.",
    "not_installed": "Android mirroring (adb and scrcpy) isn't installed on LittleBot yet: bash "
                     "scripts/setup_mirroring.sh",
    "not_paired": "No Android phone is paired yet: pair the phone with the Aosu app on the dashboard (Assistant "
                  "page, Phone mirroring).",
    "not_ready": "LittleBot has an error right now.",
    "no_phone": ("The phone with the Aosu app didn't answer on the Wi-Fi. On it, switch Wireless debugging on "
                 "(Settings, Developer options), on the same Wi-Fi as LittleBot."),
    "locked": ("The phone with the Aosu app is locked, and LittleBot can't unlock it. Use a phone without a screen "
               "lock at home, or let it stay unlocked at home (Samsung: Extend Unlock, trusted places)."),
    "no_app": "The Aosu app isn't on that phone.",
    "phone_in_use": "Someone is using the phone with the Aosu app.",
    "busy": "LittleBot's screen is busy with something more important right now.",
    "failed": "The door camera didn't open.",
}
# Mirroring's error codes -> the door camera's
FROM_MIRROR = {"disabled": "mirror_off", "not_paired": "not_paired", "no_phone": "no_phone", "busy": "busy",
               "not_installed": "not_installed", "not_ready": "not_ready", "unavailable": "unavailable"}


@dataclass(eq=False)
class _View:
    id: int
    camera: str  # the camera's name asked for (or the parent's default), "" = the app as it opens
    source: str  # voice | dashboard | screen | auto
    started: float
    deadline: float
    serial: str = ""
    state: str = "opening"  # opening (the phone is being got ready) | showing
    opened: str = ""  # camera | taps | app | as_it_was
    before: str = ""  # the app that was in front on an awake, unlocked phone (it comes back after)
    home: str = ""  # the phone's home screen app
    woke: bool = False  # LittleBot woke the phone: back to sleep after
    launched: bool = False  # LittleBot opened the app: the phone goes back after
    mirroring: bool = False  # its mirroring session started
    ended: bool = False
    reason: str = ""
    code: str = ""
    shown_at: float | None = None
    ready: asyncio.Event = field(default_factory=asyncio.Event)  # set once opening is over (it worked or not)
    tasks: set[asyncio.Task[Any]] = field(default_factory=set)


class DoorCameraService(Service):
    name = "doorcam"

    def __init__(self, ctx: Any, *, clock: Callable[[], float] = time.monotonic, screen: bool | None = None,
                 auto_seconds: float | None = None, max_seconds: float | None = None,
                 app_start_seconds: float | None = None, settle_seconds: float = SETTLE_S,
                 retry_seconds: float = RETRY_S, tap_gap_seconds: float = TAP_GAP_S) -> None:
        """Works the phone through ``ctx.mirror`` (its adb, its scrcpy): tests give it a MirrorService with fake
        programs. ``screen``: whether there is a screen to show on (default: not in a headless run)."""
        super().__init__()
        self.ctx = ctx
        self.cfg = ctx.config.door_camera
        self._clock = clock
        self._screen = (not ctx.config.display.headless) if screen is None else bool(screen)
        self._auto_s = float(self.cfg.auto_seconds) if auto_seconds is None else float(auto_seconds)
        self._max_s = float(self.cfg.max_minutes) * 60.0 if max_seconds is None else float(max_seconds)
        self._app_s = float(self.cfg.app_start_seconds) if app_start_seconds is None else float(app_start_seconds)
        self._settle_s = float(settle_seconds)
        self._retry_s = float(retry_seconds)
        self._tap_gap_s = float(tap_gap_seconds)
        self._lock = threading.RLock()
        self._show_lock = asyncio.Lock()
        self._view: _View | None = None
        self._ids = 0
        self._loop: asyncio.AbstractEventLoop | None = None
        self._jobs: set[Any] = set()  # door alerts being opened, phones being put back
        self._finishing: set[Any] = set()
        self._last: dict[str, Any] | None = None
        self._last_auto: dict[str, Any] | None = None
        self.last_error: str | None = None
        self._subs: list[Subscription] = []

    # ================================================================ lifecycle
    async def start(self) -> None:  # type: ignore[override]
        self._bind_loop()
        bus = self.ctx.bus
        if not self._subs:
            self._subs = [
                bus.subscribe(DOOR_EVENT, self._on_door_event),
                bus.subscribe(MIRROR_STOPPED, self._on_mirror_stopped),
                bus.subscribe(Topics.STOP_ALL, lambda _e: self.close_view("stop all")),
                bus.subscribe(Topics.STATE_CHANGED, self._on_state),
                bus.subscribe(Topics.SETTINGS_CHANGED, self._on_setting),
            ]
        why = self.unavailable_reason()
        if why is None:
            self.set_status(ServiceStatus.RUNNING, "" if self.switched_on else "switched off on the dashboard")
        elif not self.cfg.enabled:
            self.set_status(ServiceStatus.DISABLED, why)
        else:  # no screen or no mirroring: degraded, like the other views without one
            self.set_status(ServiceStatus.DEGRADED, why)

    async def stop(self, reason: str | None = None) -> Any:  # type: ignore[override]
        """``await stop()``: the subsystem shuts down (the view closes and the phone is put back first)."""
        await self.close(reason or "shutdown")
        for sub in self._subs:
            sub.cancel()
        self._subs.clear()
        self.set_status(ServiceStatus.STOPPED)

    # ================================================================ settings and gates
    def _mirror(self) -> Any:
        return getattr(self.ctx, "mirror", None)

    @property
    def _package(self) -> str:
        return str(self.cfg.app_package)

    def setting(self, key: str) -> Any:
        default = {"enabled": False, "auto": True, "events": ["doorbell", "person", "package"], "phone": "",
                   "camera": ""}[key]
        name = "auto_events" if key == "events" else key
        try:
            return self.ctx.settings.get(f"door_camera.{name}", default)
        except Exception:  # noqa: BLE001
            return default

    @property
    def switched_on(self) -> bool:
        return bool(self.setting("enabled"))

    def auto_kinds(self) -> list[str]:
        got = self.setting("events")
        got = got if isinstance(got, (list, tuple)) else []
        return [k for k in KINDS if k in {str(x).lower() for x in got}]

    def unavailable_reason(self) -> str | None:
        if not self.cfg.enabled:
            return "switched off in LittleBot's config (door_camera.enabled)"
        if not self._screen:
            return "no screen (headless run)"
        mirror = self._mirror()
        if mirror is None:
            return "phone mirroring isn't running"
        try:
            if mirror.unavailable_reason() is not None:
                return "phone mirroring isn't available (mirror.enabled in the config, or no screen)"
        except Exception:  # noqa: BLE001
            return "phone mirroring isn't available"
        return None

    def check(self) -> str | None:
        """Why the view can't open now (an ``ERRORS`` code), else None. Cheap: nothing is run."""
        if self.unavailable_reason() is not None:
            return "unavailable"
        if not self.switched_on:
            return "disabled"
        mirror = self._mirror()
        why = mirror.check("android")
        if why is not None:
            return FROM_MIRROR.get(why, "unavailable")
        if not mirror.phones():
            return "not_paired"
        return None

    def offered(self) -> bool:
        """The voice may offer it: it exists, the parent switched it on and a phone is paired."""
        return self.check() in (None, "not_ready")

    # ================================================================ showing
    @property
    def active(self) -> bool:
        v = self._view
        return v is not None and not v.ended

    def _seconds_for(self, source: str) -> float:
        return self._auto_s if source == "auto" else self._max_s

    def keep_open(self, source: str = "voice") -> bool:
        """The view on the screen stays open longer (``auto_seconds`` / ``max_minutes`` from now). True if one was."""
        v = self._view
        if v is None or v.ended:
            return False
        v.deadline = max(v.deadline, self._clock() + self._seconds_for(source))
        if source != "auto":
            v.source = source if source in SOURCES else "voice"
        return True

    async def show(self, camera: Any = None, *, source: str = "voice") -> dict[str, Any]:
        """Open the door camera on the screen (by name, else the parent's default); see the module docstring."""
        self._bind_loop()
        source = source if source in SOURCES else "voice"
        asked = clean_name(camera)
        default = clean_name(self.setting("camera"))
        names = [n for n in dict.fromkeys(n for n in (asked, default) if n)]
        why = self.check()
        if why is not None:
            return self._fail(why)
        async with self._show_lock:
            v = self._view
            if v is not None and not v.ended:
                if source == "auto" or not asked or P.words(asked) == P.words(v.camera):  # (an alert never switches)
                    self.keep_open(source)
                    return self._ok(v, already=True)
                await self.close("switching cameras")
            await self._wait_finishing()
            serial = await self._mirror().find_phone(str(self.setting("phone") or ""))
            if not serial:
                return self._fail("no_phone")
            v = self._new_view(names[0] if names else "", source, serial)
            try:
                why = await self._prepare(v, names)
            except asyncio.CancelledError:
                v.ready.set()
                self._drop(v)
                raise
            except Exception:  # noqa: BLE001
                log.exception("doorcam: opening the door camera failed")
                why = "failed"
            v.ready.set()
            if why is None and v.ended:  # closed while opening (STOP, "close the camera"): already put back
                return self._fail("failed", log_it=False)
            if why is not None:
                self._drop(v)
                return self._fail(why)
            v.state, v.shown_at = "showing", self._clock()
            v.deadline = self._clock() + self._seconds_for(source)
            self._spawn(v, self._time_limit(v))
            log.info("doorcam: the door camera is on the screen (%s%s, from %s)", v.opened,
                     f" {v.camera!r}" if v.opened == "camera" else "", source)
            self._publish(SHOWING, {"camera": v.camera, "opened": v.opened})
            return self._ok(v)

    def _new_view(self, camera: str, source: str, serial: str) -> _View:
        self._ids += 1
        now = self._clock()
        v = _View(id=self._ids, camera=camera, source=source, started=now, deadline=now + self._seconds_for(source),
                  serial=serial)
        with self._lock:
            self._view = v
        return v

    async def _prepare(self, v: _View, names: list[str]) -> str | None:
        """Steps 2 and 3 of the module docstring: an error code, or None once the app is on LittleBot's screen."""
        st = await self._state(v)
        if v.source == "auto" and st.in_use(self._package):
            return "phone_in_use"
        if st.awake and st.locked is not True:
            v.before = st.front
        if st.awake is False:
            await self._adb(v, *P.WAKE)
            v.woke = True
            await asyncio.sleep(self._settle_s)
            st = await self._state(v)
        as_it_was = st.front == self._package
        if not as_it_was and st.locked:
            await self._adb(v, *P.DISMISS)
            await asyncio.sleep(self._settle_s)
            st = await self._state(v)
            as_it_was = st.front == self._package
            if st.locked and not as_it_was:
                return "locked"
        if v.ended:
            return None
        if not as_it_was:
            _rc, out = await self._adb(v, *P.launch(self._package))
            if not P.launched(out):
                return "no_app"
            v.launched = True
        if v.ended:
            return None
        res = await self._mirror().begin("android", source=v.source, serial=v.serial, label=LABEL)
        if not res.get("ok"):
            return FROM_MIRROR.get(str(res.get("error") or ""), "failed")
        v.mirroring = True
        if v.ended:  # closed meanwhile: its mirroring too
            self._stop_mirroring(v, v.reason or "closed")
            return None
        log.info("doorcam: opening the door camera on the phone (from %s)", v.source)
        self._publish(STARTED, {"camera": v.camera, "source": v.source})
        v.opened = "as_it_was" if as_it_was else await self._open_camera(v, names)
        return None

    async def _open_camera(self, v: _View, names: list[str]) -> str:
        """On the app's start screen: tap the camera's name ("camera"), else the config's taps ("taps"), else
        leave it ("app")."""
        taps = list(self.cfg.taps)
        if not names and not taps:
            return "app"
        await asyncio.sleep(self._app_s)
        for attempt in range(2 if names else 0):
            if v.ended:
                return "app"
            _rc, xml = await self._adb(v, *P.UI, timeout=UI_S)
            for name in names:
                spot = P.find_camera(xml, name, self._package)
                if spot is not None and not v.ended:
                    await self._adb(v, *P.tap(*spot))
                    return "camera"
            if attempt == 0:
                await asyncio.sleep(self._retry_s)  # the app may still be loading its cameras
        if taps and not v.ended:
            _rc, out = await self._adb(v, *P.SIZE)
            size = P.parse_size(out)
            if size is not None:
                for i, (x, y) in enumerate(taps):
                    if v.ended:
                        break
                    if i:
                        await asyncio.sleep(self._tap_gap_s)
                    await self._adb(v, *P.tap(x * size[0], y * size[1]))
                return "taps"
        if names:
            log.info("doorcam: no camera called %r on the app's screen", names[0])
        return "app"

    async def _state(self, v: _View) -> P.PhoneState:
        _rc, out = await self._adb(v, *P.STATE)
        st = P.parse_state(out)
        v.home = st.home or v.home
        return st

    async def _adb(self, v: _View, *args: str, timeout: float = ADB_S) -> tuple[int, str]:
        return await self._mirror().adb("-s", v.serial, *args, timeout=timeout)

    async def _time_limit(self, v: _View) -> None:
        while not v.ended:
            left = v.deadline - self._clock()
            if left <= 0:
                self.close_view("the time is up")
                return
            await asyncio.sleep(min(left, 1.0))

    # ================================================================ closing and putting the phone back
    def close_view(self, reason: str = "closed", *, code: str = "") -> bool:
        """The view off, the face back, the phone put back. Any thread. True if it was on."""
        with self._lock:
            v = self._view
            if v is None or v.ended:
                return False
            v.ended = True
            v.reason = str(reason or "closed")[:80]
            v.code = str(code or "")[:20]
            self._view = None
        seconds = max(0.0, self._clock() - v.started)
        if v.mirroring:
            self._last = {"camera": v.camera, "reason": v.reason, "opened": v.opened or None,
                          "seconds": round(seconds, 1), "source": v.source, "at": time.time()}
            log.info("doorcam: the door camera closed (%s) after %.0f s", v.reason, seconds)
            self._publish(STOPPED, {"camera": v.camera, "reason": v.reason, "code": v.code or None})
        self._schedule(self._finish(v), finishing=True)
        return True

    async def close(self, reason: str = "closed") -> bool:
        """``close_view``, then wait (a little) until the phone is put back."""
        closed = self.close_view(reason)
        await self._wait_finishing(FINISH_WAIT_S)
        return closed

    def _drop(self, v: _View) -> None:
        """A view that didn't open: forget it and put the phone back (nothing was shown)."""
        with self._lock:
            if self._view is v:
                self._view = None
            if v.ended:
                return
            v.ended = True
        self._schedule(self._finish(v), finishing=True)

    def _stop_mirroring(self, v: _View, reason: str) -> None:
        mirror = self._mirror()
        try:
            st = mirror.status() if mirror is not None else {}
        except Exception:  # noqa: BLE001
            st = {}
        if v.mirroring and st.get("active") and st.get("label") == LABEL:  # (never someone's own mirroring)
            mirror.stop_mirroring(reason)

    def _mirrored_by_someone(self) -> bool:
        try:
            st = self._mirror().status()
        except Exception:  # noqa: BLE001
            return False
        return bool(st.get("active")) and st.get("label") != LABEL

    async def _finish(self, v: _View) -> None:
        current = asyncio.current_task()
        for t in list(v.tasks):
            if t is not current:
                t.cancel()
        with contextlib.suppress(asyncio.TimeoutError):
            await asyncio.wait_for(v.ready.wait(), UI_S + ADB_S * 2)  # opening is over first
        self._stop_mirroring(v, v.reason or "closed")
        if not (v.launched or v.woke):
            return
        try:
            if v.launched:
                back = v.before if v.before not in ("", self._package, v.home) and P.PACKAGE_RE.match(v.before) \
                    else ""
                await self._adb(v, *(P.launch(back) if back else P.HOME))
            if v.woke and not self._mirrored_by_someone():  # ("mirror my phone" meanwhile: it stays awake)
                await self._adb(v, *P.SLEEP)
            log.info("doorcam: the phone was put back")
        except Exception:  # noqa: BLE001
            log.debug("doorcam: putting the phone back failed", exc_info=True)

    async def _wait_finishing(self, timeout: float | None = None) -> None:
        pending = [f for f in list(self._finishing) if not f.done()]
        if pending:
            await asyncio.wait([asyncio.wrap_future(f) if not isinstance(f, asyncio.Future) else f
                                for f in pending], timeout=timeout)

    # ================================================================ by itself, on a door alert
    def _on_door_event(self, event: Event) -> None:
        """A door alert (any thread): opens the view when everything allows it (module docstring)."""
        data = event.data or {}
        kind = str(data.get("kind") or "other")
        camera = clean_name(data.get("camera"))
        why = self.auto_why_not(kind, said=bool(data.get("said")))
        if why == "showing":
            self.keep_open("auto")
            return
        if why is not None:
            if why != "off":
                log.info("doorcam: a %s alert didn't open the door camera (%s)", kind, why)
                self._last_auto = {"kind": kind, "camera": camera, "why": why, "at": time.time()}
            return
        self._schedule(self._auto_show(kind, camera))

    def auto_why_not(self, kind: str, *, said: bool = True) -> str | None:
        """Why a door alert of ``kind`` doesn't open the view now, else None ("showing": one is open)."""
        why = self.check()
        if why in ("unavailable", "disabled"):
            return "off"
        if not self.setting("auto"):
            return "auto_off"
        if kind not in self.auto_kinds():
            return "kind_off"
        if why is not None:
            return why
        if self.ctx.state.state == RobotState.SLEEPING:
            return "asleep"  # nobody asked for it: LittleBot isn't woken (asked for, it is: mirroring's make_room)
        if not said:
            return "not_said"
        if self.active:
            return "showing"
        if self._talking():
            return "talking"
        if self._screen_busy():
            return "screen_busy"
        return None

    async def _auto_show(self, kind: str, camera: str) -> None:
        res = await self.show(camera or None, source="auto")
        self._last_auto = {"kind": kind, "camera": camera, "why": None if res.get("ok") else res.get("error"),
                           "at": time.time()}

    def _talking(self) -> bool:
        """A voice chat is going on (it holds the speaker above a video, or the assistant says so)."""
        try:
            lease = self.ctx.arbiter.holder(Resource.AUDIO_OUT)
            if lease is not None and int(lease.priority) > int(Priority.MEDIA):
                return True
        except Exception:  # noqa: BLE001
            pass
        assistant = getattr(self.ctx, "assistant", None)
        try:
            return bool(assistant is not None and assistant.status().get("active"))
        except Exception:  # noqa: BLE001
            return False

    def _screen_busy(self) -> bool:
        """Something more important than a card has the screen: a video (starting), a game, an activity, the
        browser, mirroring or the baby camera."""
        try:
            lease = self.ctx.arbiter.holder(Resource.SCREEN)
            if lease is not None and int(lease.priority) > int(Priority.CONVERSATION):
                return True
        except Exception:  # noqa: BLE001
            pass
        if self.ctx.state.state in (RobotState.PLAYING_MEDIA, RobotState.PLAYING_ACTIVITY):
            return True
        media = getattr(self.ctx, "media", None)
        try:
            if media is not None and (media.status() or {}).get("state") in ("loading", "playing"):
                return True
        except Exception:  # noqa: BLE001
            pass
        acts = getattr(self.ctx, "activities", None)
        try:
            return bool(acts is not None and acts.status().get("running"))
        except Exception:  # noqa: BLE001
            return False

    # ================================================================ the parent's settings
    def change(self, values: dict[str, Any], *, source: str = "dashboard") -> str:
        """Set any of enabled / auto / auto_events / phone / camera; says the settings after ("error: ..." if not)."""
        values = values if isinstance(values, dict) else {}
        clean: dict[str, Any] = {}
        for key in ("enabled", "auto"):
            if values.get(key) is not None:
                clean[key] = bool(values[key])
        if values.get("auto_events") is not None:
            got = values["auto_events"]
            if not isinstance(got, (list, tuple)) or any(str(k).lower() not in KINDS for k in got):
                return "error: auto_events is a list of: " + ", ".join(KINDS)
            wanted = {str(k).lower() for k in got}
            clean["auto_events"] = [k for k in KINDS if k in wanted]
        if values.get("phone") is not None:
            key = str(values["phone"]).strip()
            mirror = self._mirror()
            if key and (mirror is None or mirror.phone(key) is None):
                return "error: that phone isn't paired (pair it under Phone mirroring first)"
            clean["phone"] = key
        if values.get("camera") is not None:
            clean["camera"] = clean_name(values["camera"])
        for key, value in clean.items():
            self.ctx.settings.set(f"door_camera.{key}", value, source=source)
        on = "on" if self.switched_on else "off"
        return f"ok: the door camera is {on}; by itself on: {', '.join(self.auto_kinds()) or 'nothing'}" + \
            ("" if self.setting("auto") else " (switched off)")

    # ================================================================ status
    def status(self) -> dict[str, Any]:
        """What the dashboard shows (no secret: adb keeps its own keys)."""
        why = self.unavailable_reason()
        mirror = self._mirror()
        try:
            phones = [{k: p.get(k) for k in ("guid", "address", "name")} for p in mirror.phones()] if mirror else []
        except Exception:  # noqa: BLE001
            phones = []
        problem = self.check()
        out: dict[str, Any] = {
            "available": why is None, "detail": why, "enabled": self.switched_on, "auto": bool(self.setting("auto")),
            "auto_events": self.auto_kinds(), "kinds": list(KINDS), "phone": str(self.setting("phone") or ""),
            "camera": str(self.setting("camera") or ""), "phones": phones, "app_package": self._package,
            "problem": problem, "problem_detail": ERRORS.get(problem or "", "") or None,
            "auto_seconds": self._auto_s, "max_minutes": round(self._max_s / 60.0, 1), "taps": len(self.cfg.taps),
            "active": False, "state": None, "source": None, "camera_now": None, "opened": None, "seconds": None,
            "seconds_left": None, "last": dict(self._last) if self._last else None,
            "last_auto": dict(self._last_auto) if self._last_auto else None, "last_error": self.last_error}
        v = self._view
        if v is not None and not v.ended:
            now = self._clock()
            out.update({"active": True, "state": v.state, "source": v.source, "camera_now": v.camera,
                        "opened": v.opened or None, "seconds": round(max(0.0, now - v.started), 1),
                        "seconds_left": round(max(0.0, v.deadline - now), 1)})
        return out

    # ================================================================ bus callbacks (any thread)
    def _on_mirror_stopped(self, event: Event) -> None:
        if event.get("label") == LABEL:
            self.close_view(str(event.get("reason") or "the mirroring stopped"))

    def _on_state(self, event: Event) -> None:
        if event.get("new") in _CLOSE_STATES:
            self.close_view("LittleBot went to sleep" if event.get("new") == RobotState.SLEEPING.value else "an error")

    def _on_setting(self, event: Event) -> None:
        if event.get("key") == "door_camera.enabled" and not event.get("value"):
            self.close_view("switched off")

    # ================================================================ plumbing
    def _spawn(self, v: _View, coro: Any) -> asyncio.Task[Any]:
        task = asyncio.get_running_loop().create_task(coro)
        v.tasks.add(task)
        task.add_done_callback(v.tasks.discard)
        return task

    def _schedule(self, coro: Any, *, finishing: bool = False) -> None:
        """Run ``coro`` on the robot's loop, from any thread."""
        loop = self._loop
        if loop is None or loop.is_closed():
            coro.close()
            return
        try:
            running = asyncio.get_running_loop()
        except RuntimeError:
            running = None
        try:
            fut: Any = loop.create_task(coro) if running is loop else asyncio.run_coroutine_threadsafe(coro, loop)
        except RuntimeError:
            coro.close()
            return
        for jobs in (self._jobs, self._finishing) if finishing else (self._jobs,):
            jobs.add(fut)
            fut.add_done_callback(jobs.discard)

    def _bind_loop(self) -> None:
        loop = asyncio.get_running_loop()
        if self._loop is None or self._loop.is_closed() or not self._loop.is_running():
            self._loop = loop

    def _publish(self, topic: str, data: dict[str, Any]) -> None:
        try:
            self.ctx.bus.publish(topic, data, source="doorcam")
        except Exception:  # noqa: BLE001
            log.debug("publish %s failed", topic, exc_info=True)

    def _ok(self, v: _View, *, already: bool = False) -> dict[str, Any]:
        self.last_error = None
        return {"ok": True, "camera": v.camera, "state": v.state, "opened": v.opened or None, "error": None,
                "detail": "", "already": already}

    def _fail(self, code: str, *, log_it: bool = True) -> dict[str, Any]:
        if log_it:
            self.last_error = code
            log.info("doorcam: the door camera didn't open (%s)", code)
        return {"ok": False, "camera": None, "state": None, "opened": None, "error": code,
                "detail": ERRORS.get(code, ""), "already": False}


def clean_name(text: Any) -> str:
    """A camera's name as said or typed: letters, digits, spaces, ' and -, at most ``MAX_NAME`` characters. Only ever
    matched against what the phone shows, never sent to it."""
    return " ".join(re.sub(r"[^\w' -]", " ", str(text or "")).split())[:MAX_NAME].strip()


__all__ = ["DOOR_EVENT", "ERRORS", "LABEL", "SHOWING", "STARTED", "STOPPED", "DoorCameraService", "clean_name"]
