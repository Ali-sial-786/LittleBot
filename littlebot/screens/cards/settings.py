"""LittleBot's own settings, on its screen: for a grown-up standing at the robot.

Opened by holding a finger still on the screen for 3 seconds, anywhere (``SETTINGS_HOLD_SECONDS`` in
littlebot/face/display.py: the words here that say how long are built from it; a running game stops for it):
``screens.show({"card": "settings"}, source="touch")``. Never offered to the AI (``CardType.offered=False``).

A rail of four big tabs on the left, under LittleBot's eyes (the open one filled in its colour), and a red **Close**
button top right. A tap on the eyes closes it too (the screen service), and so does Esc in the desktop simulator.
Every tab but the games is a list of rows under small headings; drag to scroll.

**Settings**: how LittleBot sounds, looks, rests and listens.

* *Sound and screen*: the speaker **Volume** and the screen **Brightness** ( - / a bar with the percent / + in steps
  of 10 %, or a tap on the bar), **Dark mode**, **Upside down** and **Info cards** (switches: a tap anywhere on the
  row). The volume goes through ``ctx.audio.set_volume`` (it clamps to the safe maximum and keeps the setting), like
  the voice's tools; the others are settings the display loop and the screen service follow (``display.brightness``,
  ``display.theme``, ``display.flipped``, ``screens.enabled``).
* *Resting*: **Go to sleep** (what the voice's ``go_to_sleep`` tool does), **Doze when quiet**
  (``face.doze_enabled``) and **Rest in the dark** (``face.screen_off_after_seconds``: a tap goes round 3, 10 and 30
  minutes and Never; what resting looks like is ``face.screen_rest``, littlebot/face/controller.py).
* *Listening and looking*: **Microphone** and **Camera** (the Privacy switches, ``ctx.privacy.set``: off at once, on
  again only with a second tap), **"Hey LittleBot"** (``wake.enabled``) and **Follow faces**
  (``vision.follow_faces``).
* *Alerts*: **Battery warnings** (``power.announce_low``, with a battery fitted) and **Door alerts**
  (``doorbell.enabled`` through the doorbell skill, once its address is set up).

**Apps**: what can take the screen. A row's button opens it (the settings card goes), and closes it while it is on.

* *Cameras*: the **Baby camera** (``ctx.nanit.show``), the **Door camera** (``ctx.doorcam.show``) and the
  home camera(s) (``ctx.homecams.show``: the row is named after the camera, e.g. **Garage camera**).
* *Photos and videos*: **Photos and videos** (the gallery card, ``ctx.capture.show_gallery``), **Take a photo**
  (``take_photo``: "say cheese", 3, 2, 1), **Record a video** (``start_video`` / ``stop_video``), **Always
  recording** (a tap goes round Auto, On, Off: ``capture.always_recording``, littlebot/capture/buffer.py) and
  **Save the last 3 minutes** (``save_buffer``: LittleBot says so; greyed while nothing is recorded).
* *Calls and phones*: **WhatsApp** (``ctx.calls.open``; Close while it is open), **Show an iPhone** and **Show an
  Android phone** (phone mirroring, ``ctx.mirror.begin``) and **Android** (``ctx.android.open``).
* *More*: **Today**, the day at a glance (the glance card, as a double tap on the face).

**Games**: every on-screen game as a big tile with the games menu's drawn icon; a tap starts it
(``ctx.games.start(id, source="screen")``): the game takes the screen and this card goes.

**Robot**: **Stop everything** (``robot.stop_all``, with what is running now), **Motors** (only where real motors
are enabled: Arm, on a second tap, and not during an emergency stop; Disarm while they are armed), the parent dashboard's address(es), the battery (when one is fitted), the
version, how long LittleBot has been on and how warm it is, **Test the screen** (the dashboard's short face demo),
**Restart LittleBot** and **Switch off** (each asks for a second tap; only where LittleBot runs as its service, and
Switch off only where ``power.allow_poweroff`` lets the battery switch the Raspberry Pi off too:
``robot.request_shutdown(restart=True)`` / ``robot.request_poweroff``), and how to open these settings.

What a row needs
----------------
A row is only there when its feature is on this robot (the service exists and its config switch is on). A feature
the parent switched off on the dashboard, that isn't set up yet, or that can't open right now (LittleBot is asleep,
the camera is off, nothing is recorded) shows greyed with a few words saying so; a tap on it only says the same.
Everything else a feature checks (memory, the screen being busy, privacy) stays its own: the row calls the feature's
own entry point with ``source="screen"`` and shows why it refused.

Arming the motors is here because the owner wants it at the robot (2026-12-06); it asks for a second tap, as the
dashboard asks for typed words, and it is refused during an emergency stop, as the dashboard's is.

Never on this screen, because a child can end up here: deleting anything, signing in or out, keys, passwords, phone numbers, contacts, chats, the
browser (grown-ups only, checked by voice) and the smart-home tiles.

How it talks to the robot
-------------------------
Through :class:`RobotLink`. A row changes at once; the change itself runs on the robot's loop, never on the display
thread (it writes SQLite, starts programs), the newest value per setting only. A change made elsewhere meanwhile
(the voice, the dashboard, an edge swipe, something opening or closing) shows up within half a second.

Keys (the simulator): the arrows move a highlight between the tabs, Close and the controls (to the nearest one that
way), Enter / space presses it; page up / down scroll; Tab goes to the next tab. Outside a chat the card goes a
minute after the last touch (``linger_seconds``), like the games menu.

Spec: ``{"card": "settings", "tab": "settings" | "apps" | "games" | "robot"}`` (default the settings; "about" still
opens the Robot tab).
"""

from __future__ import annotations

import asyncio
import logging
import math
import re
import socket
import threading
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit

import pygame

from littlebot.face.display import SETTINGS_HOLD_SECONDS
from littlebot.games import art
from littlebot.games.catalog import GAMES, GameInfo
from littlebot.screens.base import (
    BODY_PX,
    PRESENTER_BOX,
    SMALL_PX,
    TITLE_PX,
    Card,
    CardType,
    H,
    W,
    register,
)
from littlebot.screens.cards import _kit
from littlebot.screens.cards.games import COLOURS as GAME_COLOURS
from littlebot.screens.cards.games import _starter, game_icon, pick

log = logging.getLogger("littlebot.screens.settings")

KIND = "settings"
SOURCE = "screen"  # the settings' change source (bus events, logs)
TABS = ("settings", "apps", "games", "robot")
TAB_ALIASES = {"about": "robot", "cameras": "apps", "camera": "apps"}
TAB_NAMES = {"settings": "Settings", "apps": "Apps", "games": "Games", "robot": "Robot"}
TAB_COLOURS = {"settings": art.SKY, "apps": art.MINT, "games": art.TANGERINE, "robot": art.GRAPE}
TAB_HINTS = {"settings": "Changes work straight away", "apps": "Tap a button to open it",
             "games": "Tap a game to play it", "robot": "For grown-ups"}
TOUCH_LINGER = 60.0  # s without a touch before it goes (outside a chat), like the games menu
POLL_SECONDS = 0.5  # how often a change made elsewhere is picked up (in-memory reads)
NOTICE_SECONDS = 3.5
NOTICE_CHARS = 90  # a notice is at most this long (two lines in the panel)
CONFIRM_SECONDS = 5.0  # a row that asks for a second tap waits this long for it
FLASH_SECONDS = 0.18  # a tapped control lights up this long
FRICTION = 4.5  # fling slow-down, 1/s
STEP = 0.1  # the volume and the brightness move in steps of 10 %
BRIGHTNESS_MIN = 0.15  # never darker (the display's floor, littlebot/face/edge_controls.py)
DEFAULT_MAX_VOLUME = 0.8
HOLD_WORDS = f"{SETTINGS_HOLD_SECONDS:g} seconds"  # how long the hold that opens this panel is, in words
LOW_BATTERY = 20  # percent: the battery shows red below this (littlebot/face/battery_badge.py LOW_PERCENT)

# The settings this card shows (and their defaults when there are no settings: a preview).
VOLUME, BRIGHTNESS, THEME, FLIPPED, CARDS = ("audio.volume", "display.brightness", "display.theme",
                                             "display.flipped", "screens.enabled")
ALWAYS = "capture.always_recording"  # auto | on | off (littlebot/capture/buffer.py)
ALWAYS_MODES = ("auto", "on", "off")
ALWAYS_NAMES = {"auto": "Auto", "on": "On", "off": "Off"}
ALWAYS_WORDS = {"auto": "While plugged in", "on": "On the battery too", "off": "Nothing is kept"}
DOZE, REST_AFTER, REST_MODE = "face.doze_enabled", "face.screen_off_after_seconds", "face.screen_rest"
REST_STEPS = (180, 600, 1800, 0)  # s of quiet before the face rests in the dark: a tap goes round these (0: never)
MIC, CAMERA = "privacy.microphone_enabled", "privacy.camera_enabled"
PRIVACY_FLAGS = {MIC: "microphone_enabled", CAMERA: "camera_enabled"}  # setting -> ``ctx.privacy.set`` flag
WAKE, FOLLOW = "wake.enabled", "vision.follow_faces"
LOW_SAID, DOOR_SAID = "power.announce_low", "doorbell.enabled"
ARMED = "motion.physical_armed"  # littlebot.motion.controller.ARMED_KEY
DEFAULTS: dict[str, Any] = {VOLUME: 0.5, BRIGHTNESS: 1.0, THEME: "light", FLIPPED: False, CARDS: True,
                            ALWAYS: "auto", DOZE: True, REST_AFTER: 180, REST_MODE: "dark", MIC: True, CAMERA: True,
                            WAKE: True, FOLLOW: True, LOW_SAID: True, DOOR_SAID: True, ARMED: False}
SWITCHES = {"dark": THEME, "flip": FLIPPED, "cards": CARDS, "doze": DOZE, "mic": MIC, "wake": WAKE,
            "camera": CAMERA, "follow": FOLLOW, "lowbat": LOW_SAID, "door": DOOR_SAID}  # row -> its setting

# What the rows say when a feature can't be used (short, for the screen; the feature's own words are for the voice
# and the dashboard, and often name a command).
SWITCHED_OFF = "Switched off on the dashboard"
NOT_SET_UP = "Not set up yet"
CLOSED = "closed in the settings on the screen"
SHORT = {
    "asleep": "LittleBot is asleep.",
    "busy": "The screen is busy with something else.",
    "disabled": "That is switched off on the dashboard.",
    "unavailable": "That isn't available on this robot.",
    "not_set_up": "That isn't set up yet.",
    "not_installed": "That isn't set up yet.",
    "no_player": "That isn't set up yet.",
    "no_encoder": "That isn't set up yet.",
    "not_running": "The baby camera's helper isn't running.",
    "no_cameras": "No baby camera was found yet.",
    "not_paired": "No phone is paired yet.",
    "no_phone": "The phone didn't answer on the Wi-Fi.",
    "locked": "The phone is locked.",
    "no_app": "The camera's app isn't on that phone.",
    "mirror_off": "Phone mirroring is switched off.",
    "cloud_off": "The internet is switched off in Privacy.",
    "no_camera": "The camera isn't working right now.",
    "disk_full": "The storage is nearly full.",
    "no_screen": "The screen can't show it right now.",
}

# ---------------------------------------------------------------- layout (the 1024x600 canvas)
_PX, _PY, _PW, _PH = PRESENTER_BOX
TOP = _PY + _PH + 14  # 132: the panel starts under the eyes and the title
EYES_MARGIN = 14  # the screen service's tap margin round the eyes (a tap there closes): nothing of ours in it
RAIL = pygame.Rect(_PX, TOP + 6, _PW + 12, H - 14 - (TOP + 6))  # the tabs: 196 x 448 under the eyes
TAB_GAP = 14
CLOSE = pygame.Rect(W - 16 - 196, 14, 196, 96)  # top right
PANEL = pygame.Rect(RAIL.right + 16, TOP, W - 16 - (RAIL.right + 16), H - 14 - TOP)  # 780 x 454
VIEW = PANEL.inflate(-8, -8)  # what scrolls is clipped to this (the panel's inside)
TITLE_X = _PX + _PW + 20
LANE = 26  # the scrollbar's lane, right in the panel
BUTTON = 90  # every button is at least this tall (and the - / + ones this wide): ~14 mm on the glass

# the rows
ROW_H = 104
HEAD_H = 54  # a heading over a group of rows
INFO_H = 88  # a row that only says something (the battery, the version)
ROW_X = PANEL.x + 20
ROW_W = PANEL.right - LANE - 8 - ROW_X
ROW_PAD = 6  # above the first row and below the last
BAR_W = 236
SWITCH_W, SWITCH_H = 128, 64
SLEEP_W = 236
BUTTON_W = 200  # a row's button (Open, Show, Stop ...)
ICON_PX = 52

# the games' tiles
G_COLS = 2
G_GAP = 16
G_X = PANEL.x + 18
G_W = (PANEL.right - LANE - 8 - G_X - G_GAP) // G_COLS
G_H = 128
G_PAD = 16
G_ICON = 100

# The rows of each tab, in order: (id, kind). "head:<words>" is a heading, shown when a row follows it. Which rows
# are there depends on the robot (``SettingsCard.present``).
SETTINGS_ROWS: tuple[tuple[str, str], ...] = (
    ("head:Sound and screen", "head"), ("vol", "level"), ("bright", "level"), ("dark", "switch"), ("flip", "switch"),
    ("cards", "switch"),
    ("head:Resting", "head"), ("sleep", "button"), ("doze", "switch"), ("rest", "button"),
    ("head:Listening and looking", "head"), ("mic", "switch"), ("wake", "switch"), ("camera", "switch"),
    ("follow", "switch"),
    ("head:Alerts", "head"), ("lowbat", "switch"), ("door", "switch"),
)
APPS_ROWS: tuple[tuple[str, str], ...] = (
    ("head:Cameras", "head"), ("nanit", "button"), ("doorcam", "button"), ("homecams", "button"),
    ("head:Photos and videos", "head"), ("gallery", "button"), ("photo", "button"), ("video", "button"),
    ("always", "button"), ("clip", "button"),
    ("head:Calls and phones", "head"), ("whatsapp", "button"), ("iphone", "button"), ("phone", "button"),
    ("android", "button"),
    ("head:More", "head"), ("glance", "button"),
)
ROBOT_ROWS: tuple[tuple[str, str], ...] = (
    ("head:Now", "head"), ("stop", "button"), ("motors", "button"),
    ("head:About LittleBot", "head"), ("dash", "dash"), ("battery", "info"), ("software", "info"),
    ("head:Care", "head"), ("demo", "button"), ("restart", "button"), ("poweroff", "button"),
    ("note", "note"),
)
TAB_ROWS = {"settings": SETTINGS_ROWS, "apps": APPS_ROWS, "robot": ROBOT_ROWS}
APPS = tuple(rid for rid, kind in APPS_ROWS if kind != "head")  # the Apps tab's rows: each is a ``Feature``
ACTIONS = ("stop", "demo", "restart", "poweroff")  # the Robot tab's buttons that run something on the robot
CONFIRM = {  # rows that only act on a second tap: the words that ask for it
    "restart": "Tap again to restart LittleBot",
    "poweroff": "Tap again to switch LittleBot off",
    "mic": "Tap again to switch the microphone on",
    "camera": "Tap again to switch the camera on",
    "motors": "Tap again: the head and arms can move",
}
# (name, what it is) of each app, and its button: (to open it, while it is on)
APP_WORDS = {
    "nanit": ("Baby camera", "The nursery, live"),
    "doorcam": ("Door camera", "Who is at the door"),
    "homecams": ("Home camera", "Live, from the home network"),  # named after the camera(s): see _row_words
    "gallery": ("Photos and videos", "What LittleBot took"),
    "photo": ("Take a photo", "Say cheese: 3, 2, 1"),
    "video": ("Record a video", "Until you tap Stop"),
    "whatsapp": ("WhatsApp", "Video calls: call or answer"),
    "iphone": ("Show an iPhone", "Its screen, with Screen Mirroring"),
    "phone": ("Show an Android phone", "A paired phone's screen"),
    "android": ("Android", "Android apps on this screen"),
    "glance": ("Today", "The time, the weather, what's next"),
}
APP_BUTTONS = {"nanit": ("Show", "Close"), "doorcam": ("Show", "Close"), "homecams": ("Show", "Close"),
               "gallery": ("Open", "Open"),
               "photo": ("Take", "Take"), "video": ("Record", "Stop"), "whatsapp": ("Open", "Close"),
               "iphone": ("Start", "Stop"), "phone": ("Start", "Stop"), "android": ("Open", "Close"),
               "glance": ("Show", "Show"), "clip": ("Save", "Save")}
APP_ON_WORDS = {"video": "Recording now", "iphone": "Waiting for the iPhone, or showing it"}
EMPTY_WORDS = ("Nothing to open here yet", "Cameras, calls and phones are set up on the dashboard")
FAILED = {"whatsapp": "WhatsApp didn't open.", "clip": "That couldn't be saved.", "nanit": "The camera didn't open.",
          "doorcam": "The camera didn't open.", "homecams": "The camera didn't open.",
          "photo": "The photo didn't work.",
          "video": "The video didn't work."}


@dataclass(frozen=True)
class Control:
    """Something to tap: its id ("vol+", "dark", "nanit", "game:bubbles", "tab:robot", "close"), where it is now
    (scrolled), whether the arrow keys stop on it, and whether it is in the scrolling panel."""

    id: str
    rect: pygame.Rect
    focusable: bool = True
    scrolls: bool = True


@dataclass(frozen=True)
class Feature:
    """What an Apps row can do now: "ready" (its button opens it) or "off" (greyed: ``words`` say what it needs).
    Whether it is on the screen right now is separate (``RobotLink.active``)."""

    state: str = "ready"
    words: str = ""


READY = Feature()
OFF = Feature("off", SWITCHED_OFF)
NOT_SET = Feature("off", NOT_SET_UP)
ASLEEP = Feature("off", "LittleBot is asleep")  # (the cameras and the phones don't wake it; WhatsApp and Android do)


# ---------------------------------------------------------------- the robot side
class RobotLink:
    """What the settings card reads from the robot and asks of it (made from ``ctx`` when the card is built; with
    no ``ctx``, a preview's: defaults, every row, and changes kept here).

    Reads are in-memory and cheap (the settings, the battery's last reading, whether something is on the screen;
    ``features`` also looks whether a few programs and files are there). Every change runs off the display thread on
    the robot's loop (``ctx.runtime``), like the display's edge swipes: only the newest value per setting, each
    landed value (the volume as the speaker clamped it) handed back through :meth:`landed`; what opens or closes
    something is a task there (:meth:`run`). With no running loop (tests) a setting is changed at once.
    """

    def __init__(self, ctx: Any = None) -> None:
        self.ctx = ctx
        self._lock = threading.Lock()
        self._pending: dict[str, tuple[Callable[[Any], Any], Any]] = {}
        self._running: set[str] = set()
        self._landed: dict[str, Any] = {}
        self._failed: set[str] = set()
        self._local = dict(DEFAULTS)  # no ctx: the "settings"
        self.start_game = _starter(ctx) if ctx is not None else None

    # ------------------------------------------------------------ reads
    def setting(self, key: str) -> Any:
        settings = getattr(self.ctx, "settings", None)
        if settings is None:
            return self._local.get(key, DEFAULTS.get(key))
        try:
            return settings.get(key, DEFAULTS.get(key))
        except Exception:  # noqa: BLE001
            return DEFAULTS.get(key)

    def snapshot(self) -> dict[str, Any]:
        """The settings now (the volume as kept in ``audio.volume``: the speaker keeps it there)."""
        return {k: self.setting(k) for k in DEFAULTS}

    def speaker(self) -> tuple[float, float]:
        """(volume, the safe maximum), 0..1, read like the voice's tools: the speaker's own, else the setting."""
        cfg = getattr(getattr(getattr(self.ctx, "config", None), "audio", None), "speaker", None)
        top = _num(getattr(cfg, "max_volume", None), DEFAULT_MAX_VOLUME)
        audio = getattr(self.ctx, "audio", None)
        st: Any = None
        if audio is not None and hasattr(audio, "status"):
            try:
                st = audio.status()
            except Exception:  # noqa: BLE001
                st = None
        st = st if isinstance(st, dict) else {}
        v = st.get("volume")
        if not isinstance(v, (int, float)):
            v = self.setting(VOLUME)
        top = _num(st.get("max_volume"), top)
        return art.clamp(_num(v, DEFAULTS[VOLUME]), 0.0, 1.0), art.clamp(top, 0.0, 1.0)

    def battery(self) -> dict[str, Any] | None:
        """The battery's last reading (``power.battery``'s payload) when one is fitted, else None."""
        power = getattr(self.ctx, "power", None)
        if power is None:
            return None
        try:
            st = power.state()
        except Exception:  # noqa: BLE001
            return None
        if not isinstance(st, dict) or not st.get("fitted") or not isinstance(st.get("percent"), (int, float)):
            return None
        left = st.get("time_left_minutes")
        return {"percent": max(0, min(100, round(float(st["percent"])))), "charging": bool(st.get("charging")),
                "full": bool(st.get("charged")), "plugged_in": bool(st.get("plugged_in")),
                "minutes_left": round(float(left)) if isinstance(left, (int, float)) and left > 0 else None}

    def dashboard(self) -> tuple[list[str], bool]:
        """The parent dashboard's addresses as they would be typed on a phone (no "http://"), the ones another
        device can reach first; and True when only the robot itself can open it (LAN access off). Read from the
        running dashboard (``robot.dashboard.dash.urls``), else ``<hostname>.local`` and the configured port."""
        ctx = self.ctx
        dash = self._dash()
        urls = [str(u) for u in (getattr(dash, "urls", None) or []) if u]
        if not urls:
            cfg = getattr(getattr(ctx, "config", None), "dashboard", None)
            port = int(_num(getattr(dash, "port", None) or getattr(cfg, "port", None), 8765))
            urls = [f"http://{_hostname()}.local:{port}/"]
        outside = [u for u in urls if (urlsplit(u).hostname or "") not in ("127.0.0.1", "localhost", "::1")]
        return [_short(u) for u in (outside or urls)][:3], not outside

    def _robot(self) -> Any:
        return (getattr(self.ctx, "extras", None) or {}).get("robot")

    def _dash(self) -> Any:
        return getattr(getattr(self._robot(), "dashboard", None), "dash", None)

    def software(self) -> dict[str, Any]:
        """The version, how long LittleBot has been on (s) and how warm its computer is (degrees C, or None)."""
        from littlebot import __version__

        out: dict[str, Any] = {"version": str(__version__), "uptime": None, "temperature": None}
        try:
            st = self.ctx.monitor.status() if self.ctx is not None else {}
        except Exception:  # noqa: BLE001
            st = {}
        st = st if isinstance(st, dict) else {}
        if isinstance(st.get("uptime_seconds"), (int, float)):
            out["uptime"] = float(st["uptime_seconds"])
        if isinstance(st.get("temperature_c"), (int, float)):
            out["temperature"] = float(st["temperature_c"])
        return out

    def running(self) -> list[str]:
        """What is going on now, in a few words each (for the Stop everything row)."""
        ctx = self.ctx
        out: list[str] = []
        try:
            state = str(getattr(ctx.state.state, "value", ctx.state.state))
        except Exception:  # noqa: BLE001
            state = ""
        word = {"LISTENING": "a chat", "THINKING": "a chat", "SPEAKING": "talking", "PLAYING_ACTIVITY": "an activity",
                "PLAYING_MEDIA": "a video"}.get(state)
        if word:
            out.append(word)
        names = {"whatsapp": "WhatsApp", "nanit": "the baby camera", "doorcam": "the door camera",
                 "homecams": "a home camera",
                 "iphone": "a phone", "phone": "a phone", "android": "Android", "video": "a recording"}
        on = self.active()
        for name in APPS:
            if name in names and name in on and names[name] not in out:
                out.append(names[name])
        games = getattr(ctx, "games", None)
        if getattr(games, "active", False) is True:
            out.append("a game")
        return out

    # ------------------------------------------------------------ what is on this robot
    def missing(self) -> set[str]:
        """The Settings and Robot rows this robot has nothing for (no wake word, no camera, no battery ...)."""
        ctx = self.ctx
        if ctx is None:
            return set()
        out: set[str] = set()
        if getattr(ctx, "face", None) is None:
            out |= {"doze", "rest", "demo"}
        if getattr(ctx, "wake", None) is None:
            out.add("wake")
        if getattr(ctx, "vision", None) is None:
            out |= {"camera", "follow"}
        if self.battery() is None:
            out |= {"battery", "lowbat"}
        if not self._door_alerts():
            out.add("door")
        cfg = getattr(getattr(ctx, "config", None), "motion", None)
        if getattr(ctx, "motion", None) is None or not getattr(cfg, "physical_enabled", False):
            out.add("motors")  # simulated arms, head and wheels: nothing real to switch off
        robot = self._robot()
        if not callable(getattr(self._dash(), "spawn", None)):
            out.add("demo")
        service = _runs_as_service()
        if not callable(getattr(robot, "request_shutdown", None)) or not service:
            out.add("restart")  # nothing would start LittleBot again
        if not callable(getattr(robot, "request_poweroff", None)) or not service or not _poweroff_allowed(ctx):
            out.add("poweroff")  # (started by hand, the system refuses the power-off: docs/POWER.md 8.5)
        return out

    def _doorbell(self) -> Any:
        skills = getattr(self.ctx, "skills", None)
        get = getattr(skills, "get", None)
        return get("doorbell") if callable(get) else None

    def _door_alerts(self) -> bool:
        """Door alerts can arrive: the doorbell skill is on and its address is set up (docs/DOORBELL.md)."""
        skill = self._doorbell()
        try:
            return skill is not None and bool(skill.available()) and bool(skill.status().get("has_address"))
        except Exception:  # noqa: BLE001
            return False

    def features(self) -> dict[str, Feature]:
        """The Apps rows this robot has: {name: what it can do now}. A name that is missing has no row."""
        if self.ctx is None:
            return {name: READY for name in APPS}
        out: dict[str, Feature] = {}
        for find in (self._cameras, self._capture, self._calls, self._phones, self._android, self._today):
            try:
                out.update({k: v for k, v in find().items() if v is not None})
            except Exception:
                log.debug("settings card: a feature couldn't be asked", exc_info=True)
        return out

    def _cameras(self) -> dict[str, Feature | None]:
        out: dict[str, Feature | None] = {}
        nanit = getattr(self.ctx, "nanit", None)
        if nanit is not None:
            out["nanit"] = {"unavailable": None, "disabled": OFF, "not_set_up": NOT_SET, "no_player": NOT_SET,
                            "asleep": ASLEEP}.get(nanit.check(), READY)
        door = getattr(self.ctx, "doorcam", None)
        if door is not None:
            out["doorcam"] = {"unavailable": None, "disabled": OFF, "not_installed": NOT_SET, "asleep": ASLEEP,
                              "mirror_off": Feature("off", "Needs phone mirroring switched on"),
                              "not_paired": Feature("off", "No phone is paired yet")}.get(door.check(), READY)
        home = getattr(self.ctx, "homecams", None)
        if home is not None:
            why = home.check()
            if why is None and not home.cameras():
                why = "not_set_up"
            # ready: the words carry the cameras' names (the row is called after them)
            names = ", ".join(c["name"] for c in home.cameras()) if why is None else ""
            out["homecams"] = {"unavailable": None, "disabled": OFF, "not_set_up": NOT_SET, "no_player": NOT_SET,
                               "asleep": ASLEEP}.get(why, Feature("ready", names))
        return out

    def _capture(self) -> dict[str, Feature | None]:
        cap = getattr(self.ctx, "capture", None)
        if cap is None or cap.unavailable_reason() is not None:
            return {}
        why = {"unavailable": None, "disabled": OFF, "no_encoder": NOT_SET,
               "camera_off": Feature("off", "The camera is switched off"),
               "no_camera": Feature("off", "The camera isn't working"),
               "in_call": Feature("off", "The camera is in a call"),
               "disk_full": Feature("off", "The storage is nearly full")}
        out: dict[str, Feature | None] = {"gallery": READY, "photo": why.get(cap.check("photo"), READY),
                                          "video": why.get(cap.check("video"), READY)}
        cfg = getattr(getattr(self.ctx, "config", None), "capture", None)
        if getattr(cfg, "buffer_enabled", True) and hasattr(cap, "save_buffer"):
            out["always"] = READY
            out["clip"] = READY if self._buffered(cap) else Feature("off", "Nothing is recorded yet")
        return out

    @staticmethod
    def _buffered(cap: Any) -> bool:
        """The always-recording buffer holds something to save (``capture.status_buffer``: cheap)."""
        try:
            st = cap.status_buffer()
        except Exception:  # noqa: BLE001 - no way to tell: the button says why when it can't
            return True
        return not isinstance(st, dict) or _num(st.get("seconds"), 1.0) > 0

    def _calls(self) -> dict[str, Feature | None]:
        calls = getattr(self.ctx, "calls", None)
        if calls is None or not hasattr(calls, "open"):
            return {}
        return {"whatsapp": {"unavailable": None, "disabled": OFF,
                             "cloud_off": Feature("off", "Needs the internet (Privacy)"),
                             "microphone_off": Feature("off", "Needs the microphone")}.get(calls.check(SOURCE), READY)}

    def _phones(self) -> dict[str, Feature | None]:
        mirror = getattr(self.ctx, "mirror", None)
        if mirror is None:
            return {}
        why = {"unavailable": None, "bad_kind": None, "disabled": OFF, "not_installed": NOT_SET, "asleep": ASLEEP}
        out: dict[str, Feature | None] = {"iphone": why.get(mirror.check("iphone"), READY),
                                          "phone": why.get(mirror.check("android"), READY)}
        if out["phone"] is READY and not mirror.phones():
            out["phone"] = Feature("off", "No phone is paired yet")
        return out

    def _android(self) -> dict[str, Feature | None]:
        android = getattr(self.ctx, "android", None)
        if android is None:
            return {}
        return {"android": {"unavailable": None, "disabled": OFF, "not_set_up": NOT_SET}.get(android.check(), READY)}

    def _today(self) -> dict[str, Feature | None]:
        return {"glance": READY} if getattr(self.ctx, "screens", None) is not None else {}

    def active(self) -> set[str]:
        """The apps that are on right now (their button closes them). In-memory reads."""
        ctx = self.ctx
        out: set[str] = set()
        for name, attr in (("nanit", "nanit"), ("doorcam", "doorcam"), ("homecams", "homecams"), ("whatsapp", "calls"),
                           ("android", "android")):
            if getattr(getattr(ctx, attr, None), "active", False) is True:
                out.add(name)
        if isinstance(getattr(getattr(ctx, "capture", None), "recording", None), dict):
            out.add("video")
        mirror = getattr(ctx, "mirror", None)
        if getattr(mirror, "active", False) is True:
            try:
                st = mirror.status()
            except Exception:  # noqa: BLE001
                st = {}
            if not st.get("label"):  # (a labelled session is another feature's: the door camera)
                out.add({"iphone": "iphone", "android": "phone"}.get(str(st.get("kind")), "phone"))
        return out

    def whatsapp_on(self) -> bool:
        """WhatsApp (littlebot/calls) is on the screen right now."""
        return "whatsapp" in self.active()

    def airplay_name(self) -> str:
        """What LittleBot is called in an iPhone's Screen Mirroring list."""
        cfg = getattr(getattr(self.ctx, "config", None), "mirror", None)
        return str(getattr(cfg, "airplay_name", "") or "LittleBot")

    def clip_minutes(self) -> float:
        """How many minutes the always-recording buffer keeps (``capture.buffer_minutes``)."""
        cfg = getattr(getattr(self.ctx, "config", None), "capture", None)
        return _num(getattr(cfg, "buffer_minutes", None), 3.0)

    # ------------------------------------------------------------ changes
    def set_setting(self, key: str, value: Any) -> None:
        settings = getattr(self.ctx, "settings", None)
        if settings is None:
            self._local[key] = value
            return
        self._offload(key, self._setter(key), value)

    def _setter(self, key: str) -> Callable[[Any], Any]:
        """How ``key`` is changed: as the dashboard changes it (the Privacy switches through ``ctx.privacy``, the
        door alerts through their skill), else the setting itself."""
        ctx = self.ctx
        settings = ctx.settings

        def plain(v: Any) -> Any:
            return settings.set(key, v, source=SOURCE)

        if key in PRIVACY_FLAGS:
            def privacy(v: Any) -> Any:
                ctx.privacy.set(**{PRIVACY_FLAGS[key]: bool(v)})
                log.info("privacy changed in the settings on the screen: %s %s", PRIVACY_FLAGS[key],
                         "on" if v else "off")
                return bool(settings.get(key))
            return privacy
        if key == FOLLOW:
            def follow(v: Any) -> Any:
                out = settings.set(key, bool(v), source=SOURCE)
                face = getattr(ctx, "face", None)
                if not out and face is not None:
                    face.clear_gaze()  # as the dashboard's switch: the eyes let go of the face they followed
                return out
            return follow
        if key == DOOR_SAID and self._doorbell() is not None:
            def door(v: Any) -> Any:
                self._doorbell().change({"enabled": bool(v)}, source=SOURCE)
                return bool(settings.get(key))
            return door
        if key == ARMED:
            def arm(v: Any) -> Any:
                if not v:
                    log.warning("motors disarmed in the settings on the screen")
                    return settings.set(key, False, source=SOURCE)
                why = self.arm_refusal()
                if why:  # the dashboard's own checks
                    raise PermissionError(why)
                log.warning("physical motion ARMED from the settings on the screen")
                return settings.set(key, True, source=SOURCE)
            return arm
        return plain

    def set_volume(self, value: float) -> None:
        """The speaker's volume: ``ctx.audio.set_volume`` (clamps to the safe maximum and keeps the setting), else
        the setting the live voice reads (like the voice's tools and the display's edge swipe)."""
        audio = getattr(self.ctx, "audio", None)
        if audio is not None and hasattr(audio, "set_volume"):
            self._offload(VOLUME, audio.set_volume, value)
        else:
            self.set_setting(VOLUME, value)

    def disarm(self) -> None:
        """The motors off (``motion.physical_armed`` False, as the dashboard's Disarm)."""
        self.set_setting(ARMED, False)

    def arm_refusal(self) -> str:
        """Why the motors can't be armed now ("" = they can): the dashboard's checks."""
        ctx = self.ctx
        cfg = getattr(getattr(ctx, "config", None), "motion", None)
        if getattr(ctx, "motion", None) is None or not getattr(cfg, "physical_enabled", False):
            return "Real motors are switched off in the settings file"
        try:
            st = ctx.motion.status() or {}
        except Exception:  # noqa: BLE001
            st = {}
        if st.get("estop"):
            return "The emergency stop is on. Reset it on the dashboard first"
        return ""

    def motor_pack(self) -> dict[str, Any] | None:
        """The motor pack's last reading (``motion.status()["pack"]``: volts and level) when the base reads it."""
        motion = getattr(self.ctx, "motion", None)
        if motion is None:
            return None
        try:
            pack = (motion.status() or {}).get("pack")
        except Exception:  # noqa: BLE001
            return None
        return pack if isinstance(pack, dict) and isinstance(pack.get("volts"), (int, float)) else None

    def arm(self) -> None:
        """The motors on (``motion.physical_armed`` True, as the dashboard's Arm)."""
        self.set_setting(ARMED, True)

    def sleep(self, done: Callable[[bool], None]) -> None:
        """What the voice's ``go_to_sleep`` tool does: ``robot.sleep``, else the state machine. ``done(ok)``."""
        ctx = self.ctx
        if ctx is None:
            done(False)
            return

        def go(_: Any) -> bool:
            from littlebot.core.state import RobotState

            if ctx.state.state == RobotState.SLEEPING:
                return True
            robot = self._robot()
            if robot is not None and callable(getattr(robot, "sleep", None)):
                return bool(robot.sleep(SOURCE))
            return bool(ctx.state.transition(RobotState.SLEEPING, f"sleep ({SOURCE})"))

        self._offload("sleep", go, None, done=done)

    def run(self, name: str, on: bool, done: Callable[[bool, str], None]) -> None:
        """A row's button, on the robot's loop: open the app ``name`` (close it when ``on``), or one of the Robot
        tab's ``ACTIONS``. Each is the feature's own call, as the dashboard and the voice make it, with
        ``source="screen"``. ``done(ok, words)``: the words say why it didn't work (or what was saved)."""
        if self.ctx is None:
            done(False, "That only works on LittleBot itself.")
            return

        async def go() -> None:
            try:
                res = await self._do(name, on)
            except Exception:
                log.exception("settings card: %s failed", name)
                res = {"ok": False}
            res = res if isinstance(res, dict) else {"ok": bool(res)}
            ok = bool(res.get("ok"))
            done(ok, str(res.get("words") or "") if ok else screen_words(res))

        runtime = getattr(self.ctx, "runtime", None)
        coro = go()
        try:
            if runtime is not None and getattr(runtime, "running", False):
                runtime.submit(coro)
            else:
                asyncio.get_running_loop().create_task(coro)
        except RuntimeError:
            coro.close()
            done(False, "LittleBot can't do that right now.")

    async def _do(self, name: str, on: bool) -> Any:
        ctx = self.ctx
        ok = {"ok": True}
        if name == "nanit":
            if on:
                await ctx.nanit.close(CLOSED)
                return ok
            return await ctx.nanit.show(source=SOURCE)
        if name == "doorcam":
            if on:
                await ctx.doorcam.close(CLOSED)
                return ok
            return await ctx.doorcam.show(source=SOURCE)
        if name == "homecams":
            if on:
                await ctx.homecams.close(CLOSED)
                return ok
            return await ctx.homecams.show(source=SOURCE)
        if name == "whatsapp":
            if on:
                await ctx.calls.hang_up(CLOSED)
                return ok
            return await ctx.calls.open(source=SOURCE)
        if name == "gallery":
            return await ctx.capture.show_gallery(source=SOURCE)
        if name == "photo":
            return await ctx.capture.take_photo(source=SOURCE)
        if name == "video":
            if on:
                return await ctx.capture.stop_video("stopped in the settings on the screen")
            return await ctx.capture.start_video(source=SOURCE)
        if name == "clip":
            return await ctx.capture.save_buffer(source=SOURCE, announce=True)  # LittleBot says what it saved
        if name in ("iphone", "phone"):
            if on:
                await ctx.mirror.astop(CLOSED)
                return ok
            return await ctx.mirror.begin("iphone" if name == "iphone" else "android", source=SOURCE)
        if name == "android":
            if on:
                await ctx.android.close(CLOSED)
                return ok
            return await ctx.android.open(source=SOURCE)
        if name == "glance":
            return await ctx.screens.show({"card": "glance"}, source="touch")  # as the double tap on the face
        robot = self._robot()
        if name == "stop":
            log.info("STOP pressed in the settings on the screen")
            if robot is not None and callable(getattr(robot, "stop_all", None)):
                await robot.stop_all(SOURCE)
            else:  # a bare context (tests): what the big STOP publishes
                from littlebot.core.events import Topics

                ctx.bus.publish(Topics.STOP_ALL, {"source": SOURCE}, source=SOURCE)
            return ok
        if name == "demo":
            from littlebot.dashboard.routes.face_routes import run_demo

            dash = self._dash()
            dash.spawn(run_demo(dash), name="face_demo")  # the dashboard's own task: STOP and a video end it
            return ok
        if name == "restart":
            log.warning("restart asked for in the settings on the screen")
            robot.request_shutdown("restart from the settings on the screen", restart=True)
            return ok
        if name == "poweroff":
            log.warning("power-off asked for in the settings on the screen")
            robot.request_poweroff("switched off in the settings on the screen")
            return ok
        return {"ok": False}

    def busy(self, key: str) -> bool:
        """A change of ``key`` is on its way (its row keeps what was tapped meanwhile)."""
        with self._lock:
            return key in self._running or key in self._pending

    def landed(self) -> tuple[dict[str, Any], set[str]]:
        """The changes that landed since the last call ({key: value as kept}) and the keys that failed."""
        with self._lock:
            landed, failed = self._landed, self._failed
            self._landed, self._failed = {}, set()
        return landed, failed

    def _offload(self, key: str, fn: Callable[[Any], Any], value: Any,
                 done: Callable[[bool], None] | None = None) -> None:
        runtime = getattr(self.ctx, "runtime", None)
        with self._lock:
            self._pending[key] = (fn, value)
            if key in self._running:
                return  # the running worker takes the newest value
            self._running.add(key)

        def run_one() -> bool:
            with self._lock:
                item = self._pending.pop(key, None)
                if item is None:
                    self._running.discard(key)
                    return False
            try:
                out = item[0](item[1])
            except Exception:
                log.warning("settings card: could not change %s", key, exc_info=True)
                with self._lock:
                    self._failed.add(key)
                ok = False
            else:
                with self._lock:
                    self._landed[key] = out
                ok = out is not False
            if done is not None:
                done(ok)
            return True

        async def worker() -> None:
            while True:
                with self._lock:
                    if key not in self._pending:
                        self._running.discard(key)
                        return
                await asyncio.to_thread(run_one)

        if runtime is not None and getattr(runtime, "running", False):
            coro = worker()
            try:
                runtime.submit(coro)
                return
            except Exception:  # noqa: BLE001 - shutting down: do it here
                coro.close()
        while run_one():  # no loop (tests, a preview): at once
            pass


def _num(v: Any, default: float) -> float:
    try:
        f = float(v)
    except (TypeError, ValueError):
        return float(default)
    return f if math.isfinite(f) else float(default)


def _hostname() -> str:
    try:
        name = socket.gethostname().strip()
    except OSError:
        name = ""
    return name if name and "." not in name else "littlebot"


def _short(url: str) -> str:
    """ "http://192.168.1.20:8765/" -> "192.168.1.20:8765" (what to type on a phone)."""
    s = str(url).strip()
    for scheme in ("http://", "https://"):
        s = s.removeprefix(scheme)
    return s.rstrip("/")


def _runs_as_service() -> bool:
    """LittleBot runs as a systemd service of its own (scripts/systemd/littlebot.service: ``Restart=on-failure``), so
    the restart's exit code starts it again. Started by hand, a restart would only stop it."""
    try:
        with open("/proc/self/cgroup", encoding="utf-8") as f:
            units = [line.strip().rsplit("/", 1)[-1] for line in f]
    except OSError:
        return False
    return any(u.endswith(".service") and "littlebot" in u.lower() for u in units)


def _poweroff_allowed(ctx: Any) -> bool:
    """``power.allow_poweroff`` (littlebot/power/shutdown.py): on the Raspberry Pi, never in the simulation."""
    try:
        from littlebot.power.shutdown import poweroff_allowed

        return bool(poweroff_allowed(ctx.config))
    except Exception:  # noqa: BLE001
        return False


def screen_words(res: dict[str, Any]) -> str:
    """Why something didn't work, short enough for the screen: this card's words for the feature's error code,
    else the first sentence of the feature's own."""
    code = str(res.get("error") or "")
    if code in SHORT:
        return SHORT[code]
    detail = str(res.get("detail") or "").strip()
    return re.split(r"(?<=[.!?])\s", detail, maxsplit=1)[0][:NOTICE_CHARS] if detail else ""


def step_level(value: float, sign: int, lo: float, hi: float) -> float:
    """One 10 % step up or down from ``value``, on the tens (0.15 -> 0.2 -> 0.3 ...), kept in lo..hi."""
    tens = value * 10
    nxt = (math.floor(tens + 1e-6) + 1) / 10 if sign > 0 else (math.ceil(tens - 1e-6) - 1) / 10
    return round(art.clamp(nxt, lo, hi), 3)


def next_rest(seconds: Any) -> int:
    """The next of ``REST_STEPS`` after ``seconds`` (a value set elsewhere goes to the next longer one)."""
    v = int(_num(seconds, REST_STEPS[0]))
    if v in REST_STEPS:
        return REST_STEPS[(REST_STEPS.index(v) + 1) % len(REST_STEPS)]
    return next((s for s in REST_STEPS if s > v > 0), 0)


def rest_name(seconds: Any) -> str:
    """ "3 min", "Never" (the Rest in the dark row's button)."""
    v = int(_num(seconds, REST_STEPS[0]))
    if v <= 0:
        return "Never"
    return f"{v} s" if v < 60 else f"{round(v / 60)} min"


def ago(seconds: float) -> str:
    """ "3 hours", "2 days", "20 minutes" (how long LittleBot has been on)."""
    for size, one in ((86400, "day"), (3600, "hour"), (60, "minute")):
        if seconds >= size:
            n = int(seconds // size)
            return f"{n} {one}{'' if n == 1 else 's'}"
    return "less than a minute"


# ---------------------------------------------------------------- the card
class SettingsCard(Card):
    kind = KIND

    def __init__(self, spec: dict[str, Any], host: Any = None, *, link: RobotLink | None = None,
                 games: list[GameInfo] | None = None) -> None:
        super().__init__(spec, host)
        self.title = "LittleBot's settings"
        self.linger_seconds = TOUCH_LINGER  # the service: how long it stays after a chat / since the last touch
        self.link = link if link is not None else RobotLink()
        self.games = list(games if games is not None else GAMES)
        tab = str(spec.get("tab") or "settings").strip().lower()
        tab = TAB_ALIASES.get(tab, tab)
        self.tab = tab if tab in TABS else "settings"
        self.offsets = {t: 0.0 for t in TABS}  # px scrolled, per tab
        self.velocity = 0.0
        self.dragging = False
        self.focus = f"tab:{self.tab}"  # the arrow keys' highlight
        self.keyboard = False  # the highlight shows once a key was pressed (not for a finger)
        self.values = self.link.snapshot()
        self._seen = dict(self.values)  # the settings as last read (a change elsewhere is a difference)
        volume, self.max_volume = self.link.speaker()
        self.values[VOLUME] = volume
        self.battery = self.link.battery()
        self.pack = self._motor_pack()
        self.urls, self.local_only = self.link.dashboard()
        self.software = self.link.software()
        self.running: list[str] = []  # what is going on now (the Robot tab)
        self.features: dict[str, Feature] = {}  # the Apps rows this robot has
        self.active: set[str] = set()  # ... and the ones that are on right now
        self.missing: set[str] = set()  # the Settings and Robot rows this robot has nothing for
        self.busy: set[str] = set()  # rows whose button was tapped: it is on its way
        self.confirm: tuple[str, float] | None = None  # (row, until) a row waiting for its second tap
        self.notice = ""
        self.notice_until = 0.0
        self.flash: tuple[str, float] | None = None  # (control id, when) a tapped control lights up
        self.starting: str | None = None  # a game being started
        self.sleeping = False  # asked to sleep (the service closes the card when LittleBot falls asleep)
        self.clip_minutes = self.link.clip_minutes()
        self._plans: dict[str, tuple[list[tuple[str, str, int, int]], int]] | None = None
        self._poll = 0.0
        self._done_lock = threading.Lock()
        self._results: list[tuple[str, bool, str]] = []  # (what, ok, why) from the robot's loop
        self.refresh()

    # ------------------------------------------------------------ the values
    @property
    def volume(self) -> float:
        return float(self.values.get(VOLUME) or 0.0)

    @property
    def brightness(self) -> float:
        return art.clamp(_num(self.values.get(BRIGHTNESS), 1.0), BRIGHTNESS_MIN, 1.0)

    @property
    def dark(self) -> bool:
        return str(self.values.get(THEME) or "light").lower() == "dark"

    @property
    def flipped(self) -> bool:
        return bool(self.values.get(FLIPPED))

    @property
    def cards_on(self) -> bool:
        return bool(self.values.get(CARDS))

    @property
    def always(self) -> str:
        v = str(self.values.get(ALWAYS) or "auto").lower()
        return v if v in ALWAYS_MODES else "auto"

    @property
    def armed(self) -> bool:
        return bool(self.values.get(ARMED))

    @property
    def saving(self) -> bool:
        return "clip" in self.busy

    @property
    def calling(self) -> bool:
        return "whatsapp" in self.busy

    @property
    def whatsapp_on(self) -> bool:
        return "whatsapp" in self.active

    def switch_on(self, rid: str) -> bool:
        """Whether the switch of row ``rid`` is on."""
        return self.dark if rid == "dark" else bool(self.values.get(SWITCHES[rid]))

    # ------------------------------------------------------------ what is there
    def refresh(self) -> None:
        """Ask the robot again which rows it has and what they can do (opening a tab, after a button)."""
        features, missing = self.link.features(), self.link.missing()
        if set(features) != set(self.features) or missing != self.missing:
            self._plans = None
        self.features, self.missing = features, missing
        self.active = self.link.active() if self.link.ctx is not None else set()

    def feature(self, rid: str) -> Feature | None:
        f = self.features.get(rid)
        if rid == "glance" and f is not None and not self.cards_on:
            return Feature("off", "Info cards are switched off")
        return f

    def present(self, rid: str) -> bool:
        """Whether row ``rid`` is on this robot's panel."""
        if rid in APPS:
            return rid in self.features
        if rid == "battery":
            return self.battery is not None
        return rid not in self.missing

    def row_ids(self, tab: str | None = None) -> list[str]:
        """The rows of a tab, top to bottom (no headings)."""
        return [rid for rid, kind, _y, _h in self.plan(tab) if kind != "head"]

    # ------------------------------------------------------------ layout
    def tab_rect(self, name: str) -> pygame.Rect:
        i = TABS.index(name)
        h = (RAIL.h - TAB_GAP * (len(TABS) - 1)) // len(TABS)
        return pygame.Rect(RAIL.x, RAIL.y + i * (h + TAB_GAP), RAIL.w, h)

    def plan(self, tab: str | None = None) -> list[tuple[str, str, int, int]]:
        """A tab's rows as (id, kind, y in the scrolled content, height), headings included."""
        return self._plan(tab or self.tab)[0]

    def _plan(self, tab: str) -> tuple[list[tuple[str, str, int, int]], int]:
        if self._plans is None:
            self._plans = {}
            for name, rows in TAB_ROWS.items():
                out: list[tuple[str, str, int, int]] = []
                y = ROW_PAD
                head: str | None = None
                for rid, kind in rows:
                    if kind == "head":
                        head = rid
                        continue
                    if not self.present(rid):
                        continue
                    if kind == "note":
                        head = None  # (the last words stand alone)
                    if head is not None:
                        out.append((head, "head", y, HEAD_H))
                        y += HEAD_H
                        head = None
                    h = {"info": INFO_H, "dash": self._dash_layout()[1], "note": self._note_layout()[1]}.get(kind,
                                                                                                           ROW_H)
                    out.append((rid, kind, y, h))
                    y += h
                self._plans[name] = (out, y + ROW_PAD)
        return self._plans.get(tab, ([], VIEW.h))

    def content_height(self, tab: str | None = None) -> int:
        tab = tab or self.tab
        if tab == "games":
            rows = -(-len(self.games) // G_COLS)
            return 2 * G_PAD + rows * G_H + max(0, rows - 1) * G_GAP
        return self._plan(tab)[1]

    @property
    def max_offset(self) -> float:
        return max(0.0, float(self.content_height() - VIEW.h))

    @property
    def offset(self) -> float:
        return self.offsets[self.tab]

    @offset.setter
    def offset(self, value: float) -> None:
        self.offsets[self.tab] = float(value)

    def row_rect(self, rid: str, tab: str | None = None) -> pygame.Rect | None:
        """Where row ``rid`` is now (scrolled), or None when it isn't on this robot's panel."""
        tab = tab or self.tab
        for row, _kind, y, h in self.plan(tab):
            if row == rid:
                return pygame.Rect(ROW_X, int(VIEW.y + y - self.offsets[tab]), ROW_W, h)
        return None

    def tile_rect(self, i: int) -> pygame.Rect:
        """The games tab's tile ``i`` (reading order), scrolled."""
        row, col = divmod(i, G_COLS)
        return pygame.Rect(G_X + col * (G_W + G_GAP), int(VIEW.y + G_PAD + row * (G_H + G_GAP) - self.offsets["games"]),
                           G_W, G_H)

    def controls(self) -> list[Control]:
        """Everything tappable now: the tabs, Close, and the open tab's controls (scrolled; some may be out of
        the panel)."""
        out = [Control(f"tab:{t}", self.tab_rect(t), scrolls=False) for t in TABS]
        out.append(Control("close", CLOSE.copy(), scrolls=False))
        if self.tab == "games":
            return out + [Control(f"game:{g.id}", self.tile_rect(i)) for i, g in enumerate(self.games)]
        top = int(VIEW.y - self.offset)
        for rid, kind, y, h in self.plan():
            r = pygame.Rect(ROW_X, top + y, ROW_W, h)
            cy = r.centery
            if kind == "level":
                plus = pygame.Rect(r.right - BUTTON, cy - BUTTON // 2, BUTTON, BUTTON)
                bar = pygame.Rect(plus.x - 12 - BAR_W, cy - BUTTON // 2, BAR_W, BUTTON)
                minus = pygame.Rect(bar.x - 12 - BUTTON, cy - BUTTON // 2, BUTTON, BUTTON)
                out += [Control(f"{rid}-", minus), Control(f"{rid}:bar", bar, focusable=False),
                        Control(f"{rid}+", plus)]
            elif kind == "switch":
                out.append(Control(rid, r.copy()))  # the whole row: a big target
            elif kind == "button":
                w = SLEEP_W if rid == "sleep" else BUTTON_W
                out.append(Control(rid, pygame.Rect(r.right - w, cy - BUTTON // 2, w, BUTTON)))
        return out

    def control(self, cid: str) -> Control | None:
        return next((c for c in self.controls() if c.id == cid), None)

    def control_at(self, x: float, y: float) -> Control | None:
        for c in self.controls():
            if c.scrolls and not VIEW.collidepoint(x, y):
                continue  # scrolled out of the panel: not there
            if c.rect.collidepoint(x, y):
                return c
        return None

    @property
    def animating(self) -> bool:
        return (self.dragging or abs(self.velocity) > 1.0 or self.starting is not None
                or (self.flash is not None and self.t - self.flash[1] < FLASH_SECONDS))

    # ------------------------------------------------------------ logic
    def update(self, dt: float) -> None:
        super().update(dt)
        if not self.dragging and abs(self.velocity) > 1.0:
            self.offset += self.velocity * dt
            self.velocity *= math.exp(-FRICTION * dt)
        if not self.dragging:  # spring back inside the list
            lo, hi = 0.0, self.max_offset
            if self.offset < lo or self.offset > hi:
                target = lo if self.offset < lo else hi
                self.offset += (target - self.offset) * min(1.0, 12.0 * dt)
                self.velocity = 0.0
                if abs(self.offset - target) < 0.5:
                    self.offset = target
        if self.notice and self.t >= self.notice_until:
            self.notice = ""
        if self.confirm is not None and self.t >= self.confirm[1]:
            self.confirm = None
        self._take_results()
        self._poll -= dt
        if self._poll <= 0:
            self._poll = POLL_SECONDS
            self.sync()

    def sync(self) -> None:
        """Pick up what landed, and changes made elsewhere (the voice, the dashboard, an edge swipe, something
        opening or closing)."""
        landed, failed = self.link.landed()
        for key, value in landed.items():
            if key in DEFAULTS and value is not None and not self.link.busy(key):
                self.values[key] = value
        now = self.link.snapshot()
        for key, value in now.items():
            if self.link.busy(key):
                continue
            if key in failed or value != self._seen.get(key):
                self.values[key] = value
            self._seen[key] = value
        if self.tab == "apps":
            self.refresh()
        elif self.tab == "robot":
            self._read_robot()

    def _read_robot(self) -> None:
        """The Robot tab's readings: the battery, what is running, how long it has been on."""
        had = self.battery is not None
        self.battery = self.link.battery()
        if (self.battery is not None) != had:
            self._plans = None
        self.software = self.link.software()
        self.pack = self._motor_pack()
        self.running = self.link.running() if self.link.ctx is not None else []

    def _motor_pack(self) -> dict[str, Any] | None:
        read = getattr(self.link, "motor_pack", None)
        try:
            return read() if callable(read) else None
        except Exception:  # noqa: BLE001
            return None

    def _take_results(self) -> None:
        with self._done_lock:
            results, self._results = self._results, []
        for what, ok, why in results:
            if what == "sleep":
                self.sleeping = ok
                if not ok:
                    self.say_notice("LittleBot can't go to sleep right now.")
                    self.host.sound("uhoh")
            elif what.startswith("game:"):
                name = next((g.name for g in self.games if g.id == what[5:]), "That game")
                self.starting = None
                if not ok:
                    self.say_notice(why or f"{name} can't start right now.")
                    self.host.sound("uhoh")
            else:
                self._done(what, ok, why)

    def _done(self, rid: str, ok: bool, why: str) -> None:
        """A row's button finished on the robot's loop."""
        if not (ok and rid in ("restart", "poweroff")):  # (those two stay "on their way" until LittleBot is gone)
            self.busy.discard(rid)
        self.refresh()
        if not ok:
            self.say_notice(why or FAILED.get(rid, "That didn't work."))
            self.host.sound("uhoh")
        elif rid == "clip":
            self.say_notice(why or "Saved.")
        elif rid == "video":
            self.say_notice("Recording. Tap Stop to save it." if "video" in self.active else "Saved in the gallery.")
        elif rid == "iphone" and "iphone" in self.active:
            self.say_notice(f"On the iPhone: Screen Mirroring, {self.link.airplay_name()}.")
        elif rid == "restart":
            self.say_notice("Restarting. Back in about a minute.")
        elif rid == "poweroff":
            self.say_notice("Switching off. Goodbye!")
        elif rid == "stop":
            self.say_notice("Everything is stopped.")
        elif rid == "demo":
            self.host.close()  # the face shows its demo

    def _result(self, what: str) -> Callable[..., None]:
        """A callback for the robot's loop: noted, and taken in on the display thread (``update``)."""

        def done(ok: bool, why: str = "") -> None:
            with self._done_lock:
                self._results.append((what, bool(ok), str(why or "")))

        return done

    # ------------------------------------------------------------ touch
    def scroll_by(self, dy: float) -> None:
        self.offset = art.clamp(self.offset + dy, -60.0, self.max_offset + 60.0)

    def drag(self, dx: float, dy: float) -> None:
        """The finger moved by (dx, dy) canvas px (the screen service calls this while dragging)."""
        if self.max_offset <= 0:
            return
        self.dragging = True
        self.confirm = None
        self.scroll_by(-dy)
        self.velocity = art.lerp(self.velocity, -dy * 30.0, 0.5)  # ~30 fps of motion events

    def drag_end(self) -> None:
        self.dragging = False
        self.velocity = art.clamp(self.velocity, -2400.0, 2400.0)

    def tap(self, x: float, y: float) -> bool:
        self.velocity = 0.0
        self.keyboard = False
        c = self.control_at(x, y)
        if c is None:
            self.confirm = None
            return False
        if c.focusable:
            self.focus = c.id
        self.press(c.id, x)
        return True

    def key(self, name: str) -> bool:
        name = str(name or "").lower()
        if name in ("up", "down", "left", "right"):
            self.keyboard = True
            nxt = self._nearest(name)
            if nxt is not None:
                self.focus = nxt.id
                self.show_control(nxt)
            return True
        if name in ("return", "enter", "space"):
            self.keyboard = True
            c = self.control(self.focus)
            if c is None:
                self.focus = f"tab:{self.tab}"
                return True
            self.press(c.id)
            return True
        if name in ("page down", "page up"):
            self.scroll_by((1 if name == "page down" else -1) * VIEW.h * 0.8)
            return True
        if name == "tab":
            self.open_tab(TABS[(TABS.index(self.tab) + 1) % len(TABS)])
            return True
        return False

    def _nearest(self, direction: str) -> Control | None:
        """The control the highlight goes to with an arrow key: the nearest one that way."""
        controls = [c for c in self.controls() if c.focusable]
        cur = next((c for c in controls if c.id == self.focus), None)
        if cur is None:
            return next((c for c in controls if c.id == f"tab:{self.tab}"), None)
        a = cur.rect
        best: tuple[float, Control] | None = None
        slack = 24
        for c in controls:
            if c.id == cur.id:
                continue
            b = c.rect
            if direction in ("left", "right"):
                beyond = b.right <= a.left + slack if direction == "left" else b.left >= a.right - slack
                along = (a.left - b.right) if direction == "left" else (b.left - a.right)
                across = max(0, max(a.top, b.top) - min(a.bottom, b.bottom))
                off = abs(b.centery - a.centery)
            else:
                beyond = b.bottom <= a.top + slack if direction == "up" else b.top >= a.bottom - slack
                along = (a.top - b.bottom) if direction == "up" else (b.top - a.bottom)
                across = max(0, max(a.left, b.left) - min(a.right, b.right))
                off = abs(b.centerx - a.centerx)
            if not beyond:
                continue
            score = max(0, along) + 3 * across + 0.05 * off
            if best is None or score < best[0]:
                best = (score, c)
        return best[1] if best else None

    def show_control(self, c: Control) -> None:
        """Scroll so ``c`` is wholly in the panel."""
        if not c.scrolls:
            return
        r = c.rect
        if r.top < VIEW.top + 4:
            self.offset -= VIEW.top + 4 - r.top
        elif r.bottom > VIEW.bottom - 4:
            self.offset += r.bottom - (VIEW.bottom - 4)
        self.offset = art.clamp(self.offset, 0.0, self.max_offset)
        self.velocity = 0.0

    # ------------------------------------------------------------ what a press does
    def press(self, cid: str, x: float | None = None) -> None:
        self.flash = (cid, self.t)
        if self.confirm is not None and self.confirm[0] != cid:
            self.confirm = None  # a tap elsewhere: the question is off
        if cid == "close":
            self.host.sound("pop")
            self.host.close()
        elif cid.startswith("tab:"):
            self.open_tab(cid[4:])
        elif cid.startswith("game:"):
            self.play(cid[5:])
        elif cid in ("vol-", "vol+"):
            self.set_volume(step_level(self.volume, 1 if cid.endswith("+") else -1, 0.0, self.max_volume))
        elif cid in ("bright-", "bright+"):
            self.set_brightness(step_level(self.brightness, 1 if cid.endswith("+") else -1, BRIGHTNESS_MIN, 1.0))
        elif cid in ("vol:bar", "bright:bar") and x is not None:
            c = self.control(cid)
            if c is not None:
                k = art.clamp((x - c.rect.x) / max(1, c.rect.w), 0.0, 1.0)
                level = round(k * 10) / 10
                if cid == "vol:bar":
                    self.set_volume(min(level, self.max_volume))
                else:
                    self.set_brightness(max(BRIGHTNESS_MIN, level))
        elif cid == "dark":
            self.set_dark(not self.dark)
        elif cid in SWITCHES:
            self.set_switch(cid, not self.switch_on(cid))
        elif cid == "sleep":
            self.go_to_sleep()
        elif cid == "rest":
            self.set_value(REST_AFTER, next_rest(self.values.get(REST_AFTER)))
        elif cid == "always":
            self.set_always(ALWAYS_MODES[(ALWAYS_MODES.index(self.always) + 1) % len(ALWAYS_MODES)])
        elif cid == "motors":
            if self.armed:
                self.disarm()
            else:
                self.arm()
        elif cid in APPS or cid in ACTIONS:
            self.run(cid)

    def open_tab(self, name: str) -> None:
        name = TAB_ALIASES.get(name, name)
        if name not in TABS:
            return
        if name != self.tab:
            self.host.sound("pop")
            self.tab = name
            self.velocity = 0.0
            self.dragging = False
            self.confirm = None
            if name == "robot":
                self._read_robot()
            self.refresh()
        self.focus = f"tab:{name}"

    def confirmed(self, rid: str) -> bool:
        """True on the second tap of a row that asks for one (``CONFIRM``); the first only asks."""
        if self.confirm is not None and self.confirm[0] == rid and self.t < self.confirm[1]:
            self.confirm = None
            return True
        self.confirm = (rid, self.t + CONFIRM_SECONDS)
        self.host.sound("pop")
        return False

    def set_volume(self, v: float) -> None:
        v = round(art.clamp(v, 0.0, self.max_volume), 3)
        if abs(v - self.volume) < 1e-6:
            self.host.sound("boop")  # already at the end
            return
        self.values[VOLUME] = v
        self.link.set_volume(v)
        self.host.sound("click")  # at the new volume

    def set_brightness(self, v: float) -> None:
        v = round(art.clamp(v, BRIGHTNESS_MIN, 1.0), 3)
        if abs(v - self.brightness) < 1e-6:
            self.host.sound("boop")
            return
        self.values[BRIGHTNESS] = v
        self.link.set_setting(BRIGHTNESS, v)  # the display loop applies it
        self.host.sound("click")

    def set_value(self, key: str, value: Any) -> None:
        """A setting, at once on the screen and on its way to the robot."""
        self.values[key] = value
        self.link.set_setting(key, value)
        self.host.sound("click")

    def set_dark(self, on: bool) -> None:
        self.set_value(THEME, "dark" if on else "light")  # the display loop draws the next frame in it

    def set_switch(self, rid: str, on: bool) -> None:
        """A switch row. The microphone and the camera go off at once, and on again only with a second tap (a
        child can end up in this panel)."""
        if on and rid in CONFIRM and not self.confirmed(rid):
            return
        self.set_value(SWITCHES[rid], bool(on))

    def set_always(self, mode: str) -> None:
        """Always recording: auto (while plugged in), on (on the battery too, until it is low) or off. The capture
        service follows the setting (and puts "on" back to "auto" by itself)."""
        if mode in ALWAYS_MODES:
            self.set_value(ALWAYS, mode)

    def disarm(self) -> None:
        """The Motors row while armed: off in one tap."""
        if not self.armed:
            return
        self.confirm = None
        self.values[ARMED] = False
        self.link.disarm()
        self.host.sound("click")

    def arm(self) -> None:
        """The Motors row while off: armed on a second tap (the dashboard asks for typed words), never during an
        emergency stop."""
        if self.armed:
            return
        why = self.link.arm_refusal()
        if why:
            self.confirm = None
            self.host.sound("boop")
            self.say_notice(why + ".")
            return
        if not self.confirmed("motors"):
            return
        self.values[ARMED] = True
        self.link.arm()
        self.host.sound("click")

    def run(self, rid: str) -> None:
        """A row's button: an app opens (or closes, while it is on), or one of the Robot tab's actions runs."""
        if rid in self.busy:
            return
        on = rid in self.active
        if rid in APPS:
            f = self.feature(rid)
            if f is None:
                return
            if f.state == "off" and not on:  # greyed: it only says what it needs
                self.host.sound("boop")
                self.say_notice(f.words + ".")
                return
        if rid in CONFIRM and not self.confirmed(rid):
            return
        self.host.sound("click")
        self.busy.add(rid)
        self.link.run(rid, on, self._result(rid))
        self._take_results()

    def save_clip(self) -> None:
        """What the always-recording buffer holds becomes a video in the gallery."""
        self.run("clip")

    def open_whatsapp(self) -> None:
        """WhatsApp for a video call takes the screen (this card goes); tapped while it is open, it closes."""
        self.run("whatsapp")

    def go_to_sleep(self) -> None:
        if self.sleeping:
            return
        self.host.sound("click")
        self.sleeping = True
        self.link.sleep(self._result("sleep"))
        self._take_results()

    def play(self, game_id: str) -> None:
        if self.starting:
            return
        info = next((g for g in self.games if g.id == game_id), None)
        if info is None:
            return
        self.host.sound("pop")
        start = self.link.start_game
        if start is None:
            self.say_notice(f"{info.name} can't start here.")
            return
        self.starting = game_id
        start(game_id, self._result(f"game:{game_id}"))
        self._take_results()

    def say_notice(self, text: str) -> None:
        self.notice = str(text)[:NOTICE_CHARS]
        self.notice_until = self.t + NOTICE_SECONDS

    # ------------------------------------------------------------ the voice
    def command(self, action: str, args: dict[str, Any]) -> bool:
        if action == "tab":
            name = str(args.get("name") or args.get("tab") or "").strip().lower()
            name = TAB_ALIASES.get(name, name)
            if name in TABS:
                self.open_tab(name)
                return True
            return False
        if action == "scroll":
            self.scroll_by((-1 if str(args.get("direction", "down")).lower() == "up" else 1) * VIEW.h * 0.8)
            return True
        return False

    def summary(self) -> str:
        parts = [f"volume {round(self.volume * 100)}%", f"brightness {round(self.brightness * 100)}%",
                 f"dark mode {'on' if self.dark else 'off'}",
                 "the screen upside down" if self.flipped else "the screen the right way up",
                 f"info cards during chats {'on' if self.cards_on else 'off'}"]
        return ", ".join(parts)

    def describe(self) -> str:
        line = f"LittleBot's settings: {self.summary()}."
        if self.tab == "games":
            names = ", ".join(g.name for g in self.games)
            return f"{line} Showing the games: {names}."
        if self.tab == "apps":
            names = ", ".join(self._row_words(rid)[0] for rid in self.row_ids("apps"))
            return f"{line} Showing what can open on the screen: {names}."
        if self.tab == "robot":
            where = " or ".join(self.urls) or "the dashboard"
            bat = ""
            if self.battery is not None:
                charging = ", charging" if self.battery["charging"] else ""
                bat = f" The battery is at {self.battery['percent']}%{charging}."
            return f"{line} Showing the robot: the parent dashboard is at {where}.{bat}"
        return line

    def status(self) -> dict[str, Any]:
        apps = {rid: ("on" if rid in self.active else f.state) for rid, f in self.features.items()}
        return {**super().status(), "tab": self.tab, "volume": round(self.volume, 3),
                "max_volume": round(self.max_volume, 3), "brightness": round(self.brightness, 3), "dark": self.dark,
                "flipped": self.flipped, "cards": self.cards_on, "always_recording": self.always,
                "focus": self.focus, "offset": round(self.offset), "apps": apps,
                "confirm": self.confirm[0] if self.confirm else None,
                "starting": self.starting, "dashboard": list(self.urls), "battery": self.battery}

    # ------------------------------------------------------------ what the rows say
    def _asking(self, rid: str) -> bool:
        return self.confirm is not None and self.confirm[0] == rid

    def _row_words(self, rid: str) -> tuple[str, str]:
        """A row's name and the small words under it."""
        v = self.values
        if rid in CONFIRM and self._asking(rid):
            name = {"mic": "Microphone", "camera": "Camera", "restart": "Restart LittleBot",
                    "poweroff": "Switch off", "motors": "Motors"}[rid]
            return name, CONFIRM[rid]
        if rid == "vol":
            top = round(self.max_volume * 100)
            return "Volume", ("The most allowed" if self.volume >= self.max_volume - 1e-6 else f"Up to {top}%")
        if rid == "bright":
            return "Brightness", "The screen"
        if rid == "dark":
            return "Dark mode", "Night colours, glowing eyes"
        if rid == "flip":
            return "Upside down", "Turn the screen round"
        if rid == "cards":
            return "Info cards", "Pictures and facts in chats"
        if rid == "sleep":
            return "Go to sleep", "Sleepy face, quiet"
        if rid == "doze":
            return "Doze when quiet", "Sleepy eyes after a little while"
        if rid == "rest":
            if int(_num(v.get(REST_AFTER), 180)) <= 0:
                return "Rest in the dark", "Never: the face stays bright"
            return "Rest in the dark", ("The screen goes off after quiet minutes" if v.get(REST_MODE) == "off" else
                                        "The face sleeps after quiet minutes")
        if rid == "mic":
            return "Microphone", ("LittleBot can hear" if v.get(MIC) else "Off: LittleBot can't hear")
        if rid == "wake":
            if not v.get(MIC):
                return "\"Hey LittleBot\"", "Needs the microphone"
            return "\"Hey LittleBot\"", ("Wakes it for a chat" if v.get(WAKE) else "It doesn't listen for its name")
        if rid == "camera":
            return "Camera", ("LittleBot can see" if v.get(CAMERA) else "Off: LittleBot can't see")
        if rid == "follow":
            return "Follow faces", ("Needs the camera" if not v.get(CAMERA) and "camera" not in self.missing else
                                    "Its eyes look at you")
        if rid == "lowbat":
            return "Battery warnings", "Says when it needs charging"
        if rid == "door":
            return "Door alerts", "Says when someone is at the door"
        if rid == "always":
            return "Always recording", ALWAYS_WORDS[self.always]
        if rid == "clip":
            f = self.feature(rid)
            return (f"Save the last {self.clip_minutes:g} minutes",
                    f.words if f is not None and f.state == "off" else "As a video in the gallery")
        if rid in APP_WORDS:
            name, what = APP_WORDS[rid]
            f = self.feature(rid)
            if rid == "homecams" and f is not None and f.state == "ready" and f.words:
                cams = f.words.split(", ")
                name = f"{cams[0]} camera" if len(cams) == 1 else "Home cameras"
                what = "Live, from the home network" if len(cams) == 1 else f"Shows {cams[0]}; also {', '.join(cams[1:])}"
            if rid in self.active:
                return name, APP_ON_WORDS.get(rid, "On the screen now")
            return name, (f.words if f is not None and f.state == "off" else what)
        if rid == "stop":
            now = ", ".join(self.running[:2])  # (two fit beside the button)
            return "Stop everything", (f"Now: {now}" if now else "Talking, music, games, moving")
        if rid == "motors":
            words = "Armed: they can move" if self.armed else "Off: the head and arms keep still"
            pack = self.pack or {}
            if pack.get("level") == "empty":
                words = f"Batteries empty ({pack['volts']:.1f} V): charge the AAs"
            elif pack.get("level") == "low":
                words = f"Batteries low ({pack['volts']:.1f} V). " + ("Armed" if self.armed else "Off")
            return "Motors", words
        if rid == "demo":
            return "Test the screen", "A short show of faces"
        if rid == "restart":
            return "Restart LittleBot", "Back in about a minute"
        if rid == "poweroff":
            return "Switch off", "Everything stops safely first"
        if rid == "battery":
            b = self.battery or {}
            left = b.get("minutes_left")
            if b.get("full"):
                return "Battery", "Full"
            if b.get("charging"):
                return "Battery", "Charging"
            if left:
                return "Battery", f"About {ago(left * 60)} left"
            return "Battery", ("Plugged in" if b.get("plugged_in") else "On the battery")
        if rid == "software":
            s = self.software
            bits = [f"On for {ago(s['uptime'])}"] if s.get("uptime") is not None else []
            if s.get("temperature") is not None:
                bits.append(f"{round(s['temperature'])} degrees inside")
            return f"LittleBot {s.get('version', '')}".strip(), ". ".join(bits)
        return rid, ""

    def _button_words(self, rid: str) -> tuple[str, str, bool, art.Color]:
        """A row's button: (its word, its icon, dimmed, its colour)."""
        col = _ROW_COLOURS.get(rid, art.SKY)
        if rid in self.busy:
            return {"clip": "Saving", "restart": "Restarting", "poweroff": "Goodbye"}.get(rid, "Wait"), "", True, col
        if rid == "sleep":
            return "Sleep now", "sleep", self.sleeping, col
        if rid == "rest":
            off = int(_num(self.values.get(REST_AFTER), 180)) <= 0
            return rest_name(self.values.get(REST_AFTER)), "", off, col
        if rid == "always":
            return ALWAYS_NAMES[self.always], "", self.always == "off", col
        if rid == "motors":
            if self.armed:
                return "Disarm", "", False, art.STRAWBERRY
            return ("Yes, arm" if self._asking(rid) else "Arm"), "", False, col
        if rid == "stop":
            return "Stop", "", False, col
        if rid == "demo":
            return "Start", "", False, col
        if rid == "restart":
            return ("Yes, restart" if self._asking(rid) else "Restart"), "", False, col
        if rid == "poweroff":
            return ("Yes, off" if self._asking(rid) else "Switch off"), "", False, col
        on = rid in self.active
        f = self.feature(rid)
        words = APP_BUTTONS.get(rid, ("Open", "Close"))
        return words[1 if on else 0], "", f is not None and f.state == "off" and not on, col

    # ------------------------------------------------------------ drawing
    def draw(self, surf: Any) -> None:
        surf.blit(art.background(), (0, 0))
        self._draw_header(surf)
        for t in TABS:
            self._draw_tab(surf, t)
        self._draw_close(surf)
        _kit.panel(surf, PANEL, radius=28)
        clip = surf.get_clip()
        surf.set_clip(VIEW.clip(clip))
        if self.tab == "games":
            self._draw_games(surf)
        else:
            self._draw_rows(surf)
        surf.set_clip(clip)
        self._draw_scrollbar(surf)
        if self.keyboard:
            c = self.control(self.focus)
            if c is not None and (not c.scrolls or c.rect.colliderect(VIEW)):
                r = c.rect.inflate(10, 10)
                if c.scrolls:
                    surf.set_clip(PANEL.clip(clip))
                surf.blit(_focus_ring(r.w, r.h), r.topleft)
                surf.set_clip(clip)
        if self.notice:
            self._draw_notice(surf)

    def _flashing(self, cid: str) -> bool:
        return self.flash is not None and self.flash[0] == cid and self.t - self.flash[1] < FLASH_SECONDS

    def _draw_notice(self, surf: Any) -> None:
        """What a button said (why it didn't work, what was saved): a pill over the panel's foot, two lines at most."""
        lines = list(_kit.wrap(self.notice, BODY_PX, PANEL.w - 96))[:2]
        fill = art.inkier(art.STRAWBERRY, 0.15)
        if len(lines) < 2:
            pill = art.pill(self.notice, BODY_PX, art.WHITE, fill, pad=(22, 10))
            art.blit_center(surf, pill, (PANEL.centerx, PANEL.bottom - 44))
            return
        pitch = art.font(BODY_PX).get_linesize()
        imgs = [art.text(s, BODY_PX, art.WHITE, on=fill) for s in lines]
        w = max(i.get_width() for i in imgs) + 52
        h = pitch * len(imgs) + 22
        box = pygame.Rect(PANEL.centerx - w // 2, PANEL.bottom - 22 - h, w, h)
        surf.blit(art.rounded_rect(w, h, 30, fill, shadow=3), box.topleft)
        for n, img in enumerate(imgs):
            surf.blit(img, img.get_rect(midtop=(box.centerx, box.y + 12 + n * pitch)))

    def _draw_header(self, surf: Any) -> None:
        room = CLOSE.x - 16 - TITLE_X
        title = art.text(_kit.ellipsize(self.title, TITLE_PX, room), TITLE_PX, art.INK)
        surf.blit(title, title.get_rect(midleft=(TITLE_X, _PY + 38)))
        hint = TAB_HINTS[self.tab]
        if self.max_offset > 0 and self.tab != "robot":
            hint += ". Drag for more"
        sub = art.text(_kit.ellipsize(hint, SMALL_PX, room), SMALL_PX, art.INK_SOFT)
        surf.blit(sub, sub.get_rect(midleft=(TITLE_X + 2, _PY + 86)))

    def _draw_tab(self, surf: Any, name: str) -> None:
        r = self.tab_rect(name)
        on = name == self.tab
        col = TAB_COLOURS[name]
        fill = art.inkier(col, 0.18) if on else art.WHITE
        if self._flashing(f"tab:{name}"):
            fill = art.inkier(col, 0.3) if on else art.mix(art.WHITE, col, 0.25)
        border = art.inkier(col, 0.4) if on else _kit.PANEL_BORDER
        surf.blit(art.rounded_rect(r.w, r.h, 28, fill, shadow=5, border=border, border_w=3), r.topleft)
        icon = _icon(name, 46, art.WHITE if on else col)
        label = art.text(TAB_NAMES[name], BODY_PX, art.WHITE if on else art.INK, on=fill)
        w = icon.get_width() + 12 + label.get_width()  # side by side: four tabs fit the rail
        x = r.centerx - w // 2
        surf.blit(icon, icon.get_rect(midleft=(x, r.centery)))
        surf.blit(label, label.get_rect(midleft=(x + icon.get_width() + 12, r.centery + 1)))

    def _draw_close(self, surf: Any) -> None:
        r = CLOSE
        fill = art.inkier(art.STRAWBERRY, 0.3 if self._flashing("close") else 0.12)
        surf.blit(art.rounded_rect(r.w, r.h, 30, fill, shadow=5, border=art.inkier(art.STRAWBERRY, 0.4), border_w=3),
                  r.topleft)
        icon = _icon("close", 40, art.WHITE)
        label = art.text("Close", BODY_PX, art.WHITE, on=fill)
        w = icon.get_width() + 12 + label.get_width()
        x = r.centerx - w // 2
        surf.blit(icon, icon.get_rect(midleft=(x, r.centery)))
        surf.blit(label, label.get_rect(midleft=(x + icon.get_width() + 12, r.centery + 1)))

    # the rows (the settings, the apps, the robot)
    def _draw_rows(self, surf: Any) -> None:
        controls = {c.id: c.rect for c in self.controls()}
        top = int(VIEW.y - self.offset)
        before = "head"
        if not self.plan():  # (the Apps tab of a robot with none of them)
            for n, (words, px, ink) in enumerate(((EMPTY_WORDS[0], BODY_PX, art.INK),
                                                  (EMPTY_WORDS[1], SMALL_PX, _kit.TEXT_SOFT))):
                img = art.text(_kit.ellipsize(words, px, VIEW.w - 60), px, ink)
                surf.blit(img, img.get_rect(center=(VIEW.centerx, VIEW.centery - 22 + n * 48)))
            return
        for rid, kind, y, h in self.plan():
            r = pygame.Rect(ROW_X, top + y, ROW_W, h)
            first, before = before == "head", kind
            if r.bottom < VIEW.top or r.top > VIEW.bottom:
                continue
            if kind == "head":
                self._draw_head(surf, rid[5:], r)
                continue
            if not first:
                surf.blit(_divider(r.w), (r.x, r.y - 1))
            if kind == "dash":
                self._draw_dash(surf, r)
            elif kind == "note":
                self._draw_note(surf, r)
            elif kind == "info":
                self._draw_info(surf, rid, r)
            else:
                self._draw_row(surf, rid, kind, r, controls)

    def _draw_head(self, surf: Any, words: str, r: pygame.Rect) -> None:
        """A group's heading: small soft words, low in its band, with a rule running on to the right."""
        img = art.text(words, SMALL_PX, art.INK_SOFT)
        y = r.bottom - 12 - img.get_height()
        surf.blit(img, (r.x + 4, y))
        x = r.x + 4 + img.get_width() + 14
        if r.right - x > 20:
            surf.blit(_divider(r.right - x), (x, y + img.get_height() // 2))

    def _draw_row(self, surf: Any, rid: str, kind: str, r: pygame.Rect, controls: dict[str, pygame.Rect]) -> None:
        col = _ROW_COLOURS.get(rid, art.SKY)
        label, sub = self._row_words(rid)
        asking = self._asking(rid)
        f = self.feature(rid) if rid in APPS else None
        grey = f is not None and f.state == "off" and rid not in self.active
        if kind == "switch" and (self._flashing(rid) or asking):
            tint = art.mix(art.WHITE, art.STRAWBERRY if asking else col, 0.22)
            surf.blit(art.rounded_rect(r.w + 12, r.h - 8, 20, tint), (r.x - 6, r.y + 4))
        _badge(surf, rid, art.mix(col, art.INK_SOFT, 0.55) if grey else col, (r.x + 32, r.centery))
        tx = r.x + 74
        right = (controls.get(f"{rid}-") or controls.get(rid) or r).x if kind != "switch" else r.right - SWITCH_W
        room = right - 14 - tx
        name = art.text(_kit.ellipsize(label, BODY_PX, room), BODY_PX, art.INK_SOFT if grey else art.INK)
        if sub:
            ink = art.inkier(art.STRAWBERRY, 0.3) if asking else _kit.TEXT_SOFT
            sub_img = art.text(_kit.ellipsize(sub, SMALL_PX, room), SMALL_PX, ink)
            gap = 6
            y = r.centery - (name.get_height() + gap + sub_img.get_height()) // 2
            surf.blit(name, (tx, y))
            surf.blit(sub_img, (tx + 1, y + name.get_height() + gap))
        else:
            surf.blit(name, name.get_rect(midleft=(tx, r.centery + 1)))
        if kind == "level":
            self._draw_level(surf, rid, controls)
        elif kind == "switch":
            sw = pygame.Rect(r.right - SWITCH_W, r.centery - SWITCH_H // 2, SWITCH_W, SWITCH_H)
            surf.blit(_switch(self.switch_on(rid), col), sw.topleft)
        else:
            word, icon, dim, colour = self._button_words(rid)
            if asking:
                colour = art.STRAWBERRY
            self._draw_button(surf, controls[rid], word, colour, icon, self._flashing(rid), dim=dim)

    def _draw_level(self, surf: Any, rid: str, controls: dict[str, pygame.Rect]) -> None:
        col = _ROW_COLOURS[rid]
        if rid == "vol":
            v, lo, hi, cap = self.volume, 0.0, self.max_volume, self.max_volume
        else:
            v, lo, hi, cap = self.brightness, BRIGHTNESS_MIN, 1.0, 1.0
        minus, bar, plus = controls[f"{rid}-"], controls[f"{rid}:bar"], controls[f"{rid}+"]
        self._draw_button(surf, minus, "", col, "minus", self._flashing(f"{rid}-"), dim=v <= lo + 1e-6)
        self._draw_button(surf, plus, "", col, "plus", self._flashing(f"{rid}+"), dim=v >= hi - 1e-6)
        surf.blit(_bar(bar.w, 56, v, cap, col), (bar.x, bar.centery - 28))
        pct = art.text_outlined(f"{round(v * 100)}%", BODY_PX, art.WHITE, art.inkier(col, 0.55), 3)
        art.blit_center(surf, pct, (bar.centerx, bar.centery))

    def _draw_button(self, surf: Any, r: pygame.Rect, label: str, col: art.Color, icon: str, lit: bool,
                     dim: bool = False) -> None:
        fill = art.inkier(col, 0.32 if lit else 0.14)
        if dim:
            fill = art.mix(col, art.WHITE, 0.55)
        surf.blit(art.rounded_rect(r.w, r.h, 26, fill, shadow=4, border=art.inkier(col, 0.42), border_w=3), r.topleft)
        fg = art.mix(art.inkier(col, 0.3), art.WHITE, 0.25) if dim else art.WHITE
        text = art.text(label, BODY_PX, fg, on=fill) if label else None
        if text is not None and not icon:  # words only
            surf.blit(text, text.get_rect(center=(r.centerx, r.centery + 1)))
            return
        glyph = _icon(icon, 44 if label else 40, fg)
        if text is None:
            art.blit_center(surf, glyph, r.center)
            return
        w = glyph.get_width() + 10 + text.get_width()
        x = r.centerx - w // 2
        surf.blit(glyph, glyph.get_rect(midleft=(x, r.centery)))
        surf.blit(text, text.get_rect(midleft=(x + glyph.get_width() + 10, r.centery + 1)))

    # the games tab
    def _draw_games(self, surf: Any) -> None:
        for i, g in enumerate(self.games):
            r = self.tile_rect(i)
            if r.bottom < VIEW.top or r.top > VIEW.bottom:
                continue
            col = GAME_COLOURS.get(g.id, art.CANDY[i % len(art.CANDY)])
            busy = self.starting == g.id
            lit = busy or self._flashing(f"game:{g.id}")
            fill = art.mix(art.WHITE, col, 0.18) if lit else art.WHITE
            surf.blit(art.rounded_rect(r.w, r.h, 28, fill, shadow=5, border=art.inkier(col, 0.25) if lit else
                                       art.mix(col, art.WHITE, 0.15), border_w=3), r.topleft)
            ic = (r.x + 14 + G_ICON // 2, r.centery)
            art.blit_center(surf, art.circle(G_ICON / 2, art.surface(art.lighten(col, 0.55))), ic)
            art.blit_center(surf, game_icon(g.id, G_ICON - 20, col), ic)
            tx = r.x + 26 + G_ICON
            room = r.right - 14 - tx
            lines = list(_kit.wrap(g.name, BODY_PX, room))
            if len(lines) > 2:
                lines = [lines[0], _kit.ellipsize(" ".join(lines[1:]), BODY_PX, room)]
            name = _kit.text_block(lines, BODY_PX, art.INK, pitch=art.font(BODY_PX).get_linesize())
            age = art.pill(g.ages, SMALL_PX, art.INK, art.lighten(col, 0.6), pad=(12, 4))
            gap = 8
            top = r.centery - (name.get_height() + gap + age.get_height()) // 2
            surf.blit(name, (tx, top))
            surf.blit(age, (tx - 2, top + name.get_height() + gap))
            if busy:  # starting: three little dots
                for k in range(3):
                    on = int(self.t * 4) % 3 == k
                    art.blit_center(surf, art.circle(6 if on else 5, art.inkier(col, 0.2)),
                                    (r.right - 46 + k * 15, r.y + 22))

    # the robot tab's own rows
    def _chip(self, url: str) -> pygame.Surface:
        return art.pill(_kit.ellipsize(url, BODY_PX, ROW_W - 74 - 40), BODY_PX, art.INK,
                        art.mix(art.WHITE, art.SKY, 0.2), pad=(18, 8), border=art.mix(art.SKY, art.WHITE, 0.3))

    def _dash_layout(self) -> tuple[list[tuple[str, int, int]], int]:
        """The dashboard's addresses as chips, side by side while they fit: [(address, x, y in the row)], and the
        row's height."""
        x0, x, y, line = 74, 74, 80, 0
        out: list[tuple[str, int, int]] = []
        for u in self.urls:
            w = self._chip(u).get_width()
            line = self._chip(u).get_height()
            if x > x0 and x + w > ROW_W:
                x, y = x0, y + line + 10
            out.append((u, x, y))
            x += w + 14
        return out, y + line + 18

    def _draw_dash(self, surf: Any, r: pygame.Rect) -> None:
        """The parent dashboard: where to open it."""
        where = ("Only on LittleBot itself: LAN access is off" if self.local_only else
                 "On a phone or computer on the same Wi-Fi")
        self._draw_words(surf, "dashboard", art.SKY, r.x, r.y + 8, "The parent dashboard", where)
        for u, x, y in self._dash_layout()[0]:
            surf.blit(self._chip(u), (r.x + x, r.y + y))

    def _draw_info(self, surf: Any, rid: str, r: pygame.Rect) -> None:
        """A row that only says something: the battery (its level beside its name), the version."""
        label, sub = self._row_words(rid)
        y = r.y + (r.h - 68) // 2
        if rid != "battery" or self.battery is None:
            self._draw_words(surf, rid, _ROW_COLOURS.get(rid, art.GRAPE), r.x, y, label, sub)
            return
        b = self.battery
        col = art.STRAWBERRY if b["percent"] < LOW_BATTERY and not b["charging"] else art.MINT
        self._draw_words(surf, rid, col, r.x, y, label, sub, value=f"{b['percent']}%", level=b["percent"] / 100)

    def _note_layout(self) -> tuple[list[str], int]:
        lines = list(_kit.wrap(f"Hold a finger still for {HOLD_WORDS} anywhere to open these settings", BODY_PX,
                               ROW_W - 74))
        return lines, max(68, _kit.text_block(lines, BODY_PX, art.INK).get_height()) + 28

    def _draw_note(self, surf: Any, r: pygame.Rect) -> None:
        """How to open these settings."""
        block = _kit.text_block(self._note_layout()[0], BODY_PX, art.INK)
        _badge(surf, "hold", art.GRAPE, (r.x + 32, r.centery))
        surf.blit(block, (r.x + 74, r.centery - block.get_height() // 2))

    def _draw_words(self, surf: Any, icon: str, col: art.Color, x: int, y: int, label: str, sub: str = "", *,
                    value: str = "", level: float | None = None) -> None:
        """A badge, a name with small words under it, and a value beside the name (the battery's percent)."""
        h = 68
        c = (x + 32, y + h // 2)
        if level is not None:
            art.blit_center(surf, art.circle(ICON_PX // 2 + 6, art.surface(art.mix(art.WHITE, col, 0.28))), c)
            art.blit_center(surf, _battery_icon(ICON_PX - 6, level), c)
        else:
            _badge(surf, icon, col, c)
        img = art.text(label, BODY_PX, art.INK)
        if sub:
            note = art.text(_kit.ellipsize(sub, SMALL_PX, ROW_W - 74), SMALL_PX, _kit.TEXT_SOFT)
            top = c[1] - (img.get_height() + 6 + note.get_height()) // 2
            surf.blit(img, (x + 74, top))
            surf.blit(note, (x + 75, top + img.get_height() + 6))
            mid = top + img.get_height() // 2
        else:
            surf.blit(img, img.get_rect(midleft=(x + 74, c[1] + 1)))
            mid = c[1] + 1
        if value:
            v = art.text(value, BODY_PX, art.inkier(col, 0.45))
            surf.blit(v, v.get_rect(midleft=(x + 74 + img.get_width() + 18, mid)))

    def _draw_scrollbar(self, surf: Any) -> None:
        total = self.content_height()
        if total <= VIEW.h:
            return
        track_h = VIEW.h - 28
        thumb_h = max(44, int(track_h * VIEW.h / total))
        p = art.clamp(self.offset / max(1.0, self.max_offset), 0.0, 1.0)
        x = PANEL.right - LANE + 4
        y = VIEW.y + 14 + int((track_h - thumb_h) * p)
        surf.blit(art.rounded_rect(10, track_h, 5, art.mix(art.BG_BOTTOM, art.INK_SOFT, 0.15)), (x, VIEW.y + 14))
        surf.blit(art.rounded_rect(10, thumb_h, 5, art.INK_SOFT), (x, y))


_ROW_COLOURS: dict[str, art.Color] = {
    "vol": art.SKY, "bright": art.TANGERINE, "dark": art.GRAPE, "flip": art.PERIWINKLE, "cards": art.MINT,
    "sleep": art.PERIWINKLE, "doze": art.PERIWINKLE, "rest": art.GRAPE, "mic": art.STRAWBERRY, "wake": art.SKY,
    "camera": art.TANGERINE, "follow": art.MINT, "lowbat": art.MINT, "door": art.TANGERINE,
    "nanit": art.BUBBLEGUM, "doorcam": art.TANGERINE, "homecams": art.SKY, "gallery": art.GRAPE, "photo": art.SKY,
    "video": art.STRAWBERRY, "always": art.STRAWBERRY, "clip": art.STRAWBERRY, "whatsapp": art.MINT,
    "iphone": art.PERIWINKLE, "phone": art.MINT, "android": art.MINT, "glance": art.SKY,
    "stop": art.STRAWBERRY, "motors": art.TANGERINE, "software": art.GRAPE, "demo": art.BUBBLEGUM,
    "restart": art.PERIWINKLE, "poweroff": art.STRAWBERRY,
}


# ---------------------------------------------------------------- sprites (cached per theme by art.cached)
def _badge(surf: pygame.Surface, icon: str, col: art.Color, center: tuple[float, float]) -> None:
    """A row's icon on a soft disc of its colour: a deeper shade of it on the light disc, the candy colour itself
    on the dark one (dark mode)."""
    art.blit_center(surf, art.circle(ICON_PX // 2 + 6, art.surface(art.mix(art.WHITE, col, 0.28))), center)
    art.blit_center(surf, _icon(icon, ICON_PX - 6, col if art.dark() else art.inkier(col, 0.25)), center)


def _divider(w: int) -> pygame.Surface:
    return art.rounded_rect(w, 2, 1, art.mix(art.INK_SOFT, art.CREAM, 0.6))


def _focus_ring(w: int, h: int) -> pygame.Surface:
    """The arrow keys' highlight: a thick lemon ring with a plum edge (reads on any colour, either theme)."""

    def make() -> pygame.Surface:
        def draw(s: pygame.Surface, k: float) -> None:
            rect = s.get_rect()
            pygame.draw.rect(s, art.inkier(art.LEMON, 0.55), rect, int(8 * k), border_radius=int(30 * k))
            pygame.draw.rect(s, art.LEMON, rect.inflate(-2 * k, -2 * k), int(5 * k), border_radius=int(29 * k))

        return art.supersampled((w, h), draw, ss=2)

    return art.cached(("settings-focus", w, h), make)


def _switch(on: bool, col: art.Color) -> pygame.Surface:
    """A big on / off switch: the knob right and the colour on, the knob left and grey off, with the word."""
    w, h = SWITCH_W, SWITCH_H

    def make() -> pygame.Surface:
        fill = art.inkier(col, 0.12) if on else art.surface(art.mix(art.INK_SOFT, art.WHITE, 0.62))
        edge = art.inkier(col, 0.4) if on else art.ink(art.mix(art.INK_SOFT, art.INK, 0.2))
        out = pygame.Surface((w, h + 3), pygame.SRCALPHA)

        def draw(s: pygame.Surface, k: float) -> None:
            rect = pygame.Rect(0, 0, w * k, h * k)
            pygame.draw.rect(s, edge, rect, border_radius=int(h * k / 2))
            pygame.draw.rect(s, fill, rect.inflate(-6 * k, -6 * k), border_radius=int((h - 6) * k / 2))
            r = (h / 2 - 7) * k
            cx = (w - h / 2) * k if on else h / 2 * k
            pygame.draw.circle(s, (0, 0, 0, 50), (cx, h / 2 * k + 3 * k), r)
            pygame.draw.circle(s, art.WHITE, (cx, h / 2 * k), r)
            pygame.draw.circle(s, edge, (cx, h / 2 * k), r, max(1, int(2 * k)))

        out.blit(art.supersampled((w, h + 3), draw), (0, 0))
        word = art.text("On" if on else "Off", SMALL_PX, art.WHITE if on else art.INK, on=fill)
        cx = (w - h / 2 - 2) / 2 + 4 if on else (h + (w - h / 2)) / 2 + 2
        out.blit(word, word.get_rect(center=(int(cx), h // 2 + 1)))
        return out

    return art.cached(("settings-switch", on, tuple(col)), make)


def _bar(w: int, h: int, v: float, cap: float, col: art.Color) -> pygame.Surface:
    """A level bar: filled to ``v`` (0..1) in ``col``; above ``cap`` (the safe maximum) a hatched part."""
    v = round(art.clamp(v, 0.0, 1.0), 3)
    cap = round(art.clamp(cap, 0.0, 1.0), 3)

    def make() -> pygame.Surface:
        track = art.surface(art.mix(art.BG_BOTTOM, art.WHITE, 0.35))
        edge = art.ink(art.mix(art.INK_SOFT, art.INK, 0.15))
        hatch = art.ink(art.mix(art.INK_SOFT, art.WHITE, 0.25))

        def draw(s: pygame.Surface, k: float) -> None:
            rect = pygame.Rect(0, 0, w * k, h * k)
            rad = int(h * k / 2)
            pygame.draw.rect(s, edge, rect, border_radius=rad)
            inner = rect.inflate(-6 * k, -6 * k)
            pygame.draw.rect(s, track, inner, border_radius=int(rad - 3 * k))
            if cap < 1.0:  # out of bounds: stripes
                x0 = inner.x + inner.w * cap
                lane = pygame.Surface(inner.size, pygame.SRCALPHA)
                pygame.draw.rect(lane, (255, 255, 255, 255), lane.get_rect(), border_radius=int(rad - 3 * k))
                stripes = pygame.Surface(inner.size, pygame.SRCALPHA)
                step = int(14 * k)
                for sx in range(-inner.h, inner.w + inner.h, step):
                    pygame.draw.line(stripes, (*hatch, 160), (sx, inner.h), (sx + inner.h, 0), max(1, int(3 * k)))
                stripes.blit(lane, (0, 0), special_flags=pygame.BLEND_RGBA_MIN)
                s.blit(stripes, (x0, inner.y), area=pygame.Rect(x0 - inner.x, 0, inner.right - x0, inner.h))
            if v > 0:
                fw = max(inner.h, inner.w * v)
                pygame.draw.rect(s, col, pygame.Rect(inner.x, inner.y, fw, inner.h), border_radius=int(rad - 3 * k))
                shine = pygame.Rect(inner.x + inner.h * 0.3, inner.y + inner.h * 0.16, max(0, fw - inner.h * 0.6),
                                    inner.h * 0.2)
                pygame.draw.rect(s, art.lighten(col, 0.35), shine, border_radius=int(inner.h * 0.1))

        return art.supersampled((w, h), draw)

    return art.cached(("settings-bar", w, h, v, cap, tuple(col)), make)


def _battery_icon(size: int, level: float) -> pygame.Surface:
    level = round(art.clamp(level, 0.0, 1.0), 2)
    col = art.STRAWBERRY if level * 100 < LOW_BATTERY else art.MINT

    def draw(s: pygame.Surface, k: float) -> None:
        z = size * k
        ink = art.ink(art.INK)
        body = pygame.Rect(z * 0.06, z * 0.26, z * 0.78, z * 0.48)
        pygame.draw.rect(s, ink, body, border_radius=int(z * 0.1))
        pygame.draw.rect(s, ink, pygame.Rect(z * 0.84, z * 0.4, z * 0.1, z * 0.2), border_radius=int(z * 0.04))
        inner = body.inflate(-z * 0.12, -z * 0.12)
        pygame.draw.rect(s, art.surface(art.WHITE), inner, border_radius=int(z * 0.05))
        pygame.draw.rect(s, col, pygame.Rect(inner.x, inner.y, max(z * 0.05, inner.w * level), inner.h),
                         border_radius=int(z * 0.05))

    return art.cached(("settings-battery", size, level), lambda: art.supersampled((size, size), draw))


def _icon(name: str, size: int, color: art.Color) -> pygame.Surface:
    """A small drawn icon in ``color`` (cached): the tabs', the rows', the buttons'."""
    size = int(size)
    fn = _ICONS.get(name, _icon_dot)
    return art.cached(("settings-icon", name, size, tuple(color)),
                      lambda: art.supersampled((size, size), lambda s, k: fn(s, size * k, color)))


def _icon_dot(s: pygame.Surface, z: float, c: art.Color) -> None:
    pygame.draw.circle(s, c, (z / 2, z / 2), z * 0.3)


def _icon_gear(s: pygame.Surface, z: float, c: art.Color) -> None:
    cx = cy = z / 2
    for i in range(8):
        a = i * math.tau / 8
        ca, sa = math.cos(a), math.sin(a)
        w, r0, r1 = z * 0.075, z * 0.28, z * 0.47
        pts = [(cx + ca * r0 - sa * w, cy + sa * r0 + ca * w), (cx + ca * r1 - sa * w, cy + sa * r1 + ca * w),
               (cx + ca * r1 + sa * w, cy + sa * r1 - ca * w), (cx + ca * r0 + sa * w, cy + sa * r0 - ca * w)]
        pygame.draw.polygon(s, c, pts)
    pygame.draw.circle(s, c, (cx, cy), z * 0.34)
    pygame.draw.circle(s, (0, 0, 0, 0), (cx, cy), z * 0.14)


def _icon_pad(s: pygame.Surface, z: float, c: art.Color) -> None:
    body = pygame.Rect(z * 0.02, z * 0.18, z * 0.96, z * 0.64)
    pygame.draw.rect(s, c, body, border_radius=int(z * 0.3))
    hole = (0, 0, 0, 0)
    art.capsule(s, hole, (z * 0.17, z * 0.5), (z * 0.39, z * 0.5), z * 0.1)
    art.capsule(s, hole, (z * 0.28, z * 0.39), (z * 0.28, z * 0.61), z * 0.1)
    pygame.draw.circle(s, hole, (z * 0.66, z * 0.42), z * 0.07)
    pygame.draw.circle(s, hole, (z * 0.8, z * 0.58), z * 0.07)


def _icon_info(s: pygame.Surface, z: float, c: art.Color) -> None:
    pygame.draw.circle(s, c, (z / 2, z / 2), z * 0.46)
    hole = (0, 0, 0, 0)
    pygame.draw.circle(s, hole, (z / 2, z * 0.27), z * 0.07)
    art.capsule(s, hole, (z / 2, z * 0.44), (z / 2, z * 0.74), z * 0.13)


def _icon_close(s: pygame.Surface, z: float, c: art.Color) -> None:
    w = z * 0.16
    art.capsule(s, c, (z * 0.2, z * 0.2), (z * 0.8, z * 0.8), w)
    art.capsule(s, c, (z * 0.2, z * 0.8), (z * 0.8, z * 0.2), w)


def _icon_minus(s: pygame.Surface, z: float, c: art.Color) -> None:
    art.capsule(s, c, (z * 0.16, z / 2), (z * 0.84, z / 2), z * 0.17)


def _icon_plus(s: pygame.Surface, z: float, c: art.Color) -> None:
    art.capsule(s, c, (z * 0.16, z / 2), (z * 0.84, z / 2), z * 0.17)
    art.capsule(s, c, (z / 2, z * 0.16), (z / 2, z * 0.84), z * 0.17)


def _icon_speaker(s: pygame.Surface, z: float, c: art.Color) -> None:
    pygame.draw.polygon(s, c, [(z * 0.06, z * 0.36), (z * 0.24, z * 0.36), (z * 0.5, z * 0.14), (z * 0.5, z * 0.86),
                               (z * 0.24, z * 0.64), (z * 0.06, z * 0.64)])
    for r in (0.2, 0.36):
        box = pygame.Rect(z * (0.5 - r), z * (0.5 - r), z * 2 * r, z * 2 * r)
        pygame.draw.arc(s, c, box.move(z * 0.08, 0), -math.pi / 3.2, math.pi / 3.2, max(2, int(z * 0.08)))


def _icon_sun(s: pygame.Surface, z: float, c: art.Color) -> None:
    for i in range(8):
        a = i * math.tau / 8
        art.capsule(s, c, (z / 2 + math.cos(a) * z * 0.32, z / 2 + math.sin(a) * z * 0.32),
                    (z / 2 + math.cos(a) * z * 0.44, z / 2 + math.sin(a) * z * 0.44), z * 0.08)
    pygame.draw.circle(s, c, (z / 2, z / 2), z * 0.22)


def _icon_moon(s: pygame.Surface, z: float, c: art.Color) -> None:
    pygame.draw.circle(s, c, (z * 0.46, z * 0.54), z * 0.38)
    pygame.draw.circle(s, (0, 0, 0, 0), (z * 0.68, z * 0.36), z * 0.32)


def _icon_flip(s: pygame.Surface, z: float, c: art.Color) -> None:
    lw = max(2, int(z * 0.1))
    box = pygame.Rect(z * 0.14, z * 0.14, z * 0.72, z * 0.72)
    pygame.draw.arc(s, c, box, math.radians(20), math.radians(160), lw)
    pygame.draw.arc(s, c, box, math.radians(200), math.radians(340), lw)
    for ang, turn in ((20, -1), (200, -1)):
        a = math.radians(ang)
        px, py = z / 2 + math.cos(a) * z * 0.36, z / 2 - math.sin(a) * z * 0.36
        tx, ty = -math.sin(a) * turn, -math.cos(a) * turn  # along the arc, clockwise
        nx, ny = math.cos(a), -math.sin(a)
        d = z * 0.15
        pygame.draw.polygon(s, c, [(px + tx * d, py + ty * d), (px + nx * d * 0.9, py + ny * d * 0.9),
                                   (px - nx * d * 0.9, py - ny * d * 0.9)])


def _icon_card(s: pygame.Surface, z: float, c: art.Color) -> None:
    body = pygame.Rect(z * 0.06, z * 0.16, z * 0.88, z * 0.68)
    pygame.draw.rect(s, c, body, border_radius=int(z * 0.12))
    hole = (0, 0, 0, 0)
    pygame.draw.rect(s, hole, pygame.Rect(z * 0.16, z * 0.28, z * 0.3, z * 0.3), border_radius=int(z * 0.06))
    for k, y in enumerate((0.32, 0.48, 0.66)):
        art.capsule(s, hole, (z * (0.56 if k < 2 else 0.18), z * y), (z * 0.8, z * y), z * 0.07)


def _icon_sleep(s: pygame.Surface, z: float, c: art.Color) -> None:
    _icon_moon(s, z * 0.8, c)
    lw = max(2, z * 0.07)
    for k, (x, y, d) in enumerate(((0.62, 0.18, 0.16), (0.8, 0.04, 0.12))):
        x0, y0, d0 = z * x, z * y, z * d
        art.capsule(s, c, (x0, y0), (x0 + d0, y0), lw)
        art.capsule(s, c, (x0 + d0, y0), (x0, y0 + d0), lw)
        art.capsule(s, c, (x0, y0 + d0), (x0 + d0, y0 + d0), lw)


def _icon_record(s: pygame.Surface, z: float, c: art.Color) -> None:
    """Always recording: a ring with a dot in it."""
    pygame.draw.circle(s, c, (z / 2, z / 2), z * 0.42, max(2, int(z * 0.08)))
    pygame.draw.circle(s, c, (z / 2, z / 2), z * 0.2)


def _icon_save(s: pygame.Surface, z: float, c: art.Color) -> None:
    """Save: an arrow down into a tray."""
    lw = max(2, z * 0.09)
    art.capsule(s, c, (z * 0.5, z * 0.12), (z * 0.5, z * 0.6), lw)
    art.capsule(s, c, (z * 0.3, z * 0.42), (z * 0.5, z * 0.62), lw)
    art.capsule(s, c, (z * 0.7, z * 0.42), (z * 0.5, z * 0.62), lw)
    art.capsule(s, c, (z * 0.16, z * 0.84), (z * 0.84, z * 0.84), lw)


def _icon_call(s: pygame.Surface, z: float, c: art.Color) -> None:
    """A video call: a camera body with its lens wedge."""
    body = pygame.Rect(z * 0.12, z * 0.28, z * 0.5, z * 0.44)
    pygame.draw.rect(s, c, body, border_radius=max(2, int(z * 0.1)))
    pygame.draw.polygon(s, c, [(z * 0.66, z * 0.5), (z * 0.88, z * 0.3), (z * 0.88, z * 0.7)])


def _icon_globe(s: pygame.Surface, z: float, c: art.Color) -> None:
    lw = max(2, int(z * 0.07))
    pygame.draw.circle(s, c, (z / 2, z / 2), z * 0.42, lw)
    pygame.draw.ellipse(s, c, pygame.Rect(z * 0.32, z * 0.08, z * 0.36, z * 0.84), lw)
    pygame.draw.line(s, c, (z * 0.1, z / 2), (z * 0.9, z / 2), lw)
    for y in (0.3, 0.7):
        pygame.draw.line(s, c, (z * 0.18, z * y), (z * 0.82, z * y), max(1, lw - 1))


def _icon_hold(s: pygame.Surface, z: float, c: art.Color) -> None:
    pygame.draw.circle(s, c, (z / 2, z / 2), z * 0.16)
    pygame.draw.circle(s, c, (z / 2, z / 2), z * 0.3, max(2, int(z * 0.06)))
    pygame.draw.arc(s, c, pygame.Rect(z * 0.04, z * 0.04, z * 0.92, z * 0.92), math.pi * 0.1, math.pi * 1.6,
                    max(2, int(z * 0.06)))


_HOLE = (0, 0, 0, 0)  # cut out of an icon


def _icon_grid(s: pygame.Surface, z: float, c: art.Color) -> None:
    """Apps: four rounded squares."""
    for x in (0.08, 0.54):
        for y in (0.08, 0.54):
            pygame.draw.rect(s, c, pygame.Rect(z * x, z * y, z * 0.38, z * 0.38), border_radius=int(z * 0.1))


def _icon_robot(s: pygame.Surface, z: float, c: art.Color) -> None:
    """The robot: a head with two eyes and an antenna."""
    pygame.draw.rect(s, c, pygame.Rect(z * 0.1, z * 0.3, z * 0.8, z * 0.58), border_radius=int(z * 0.2))
    art.capsule(s, c, (z * 0.5, z * 0.12), (z * 0.5, z * 0.3), z * 0.08)
    pygame.draw.circle(s, c, (z * 0.5, z * 0.1), z * 0.09)
    for x in (0.34, 0.66):
        pygame.draw.rect(s, _HOLE, pygame.Rect(z * (x - 0.08), z * 0.46, z * 0.16, z * 0.24),
                         border_radius=int(z * 0.07))


def _icon_zzz(s: pygame.Surface, z: float, c: art.Color) -> None:
    """Dozing: three Zs, growing."""
    for x, y, d, w in ((0.1, 0.56, 0.3, 0.09), (0.46, 0.3, 0.24, 0.08), (0.72, 0.1, 0.18, 0.07)):
        x0, y0, d0, lw = z * x, z * y, z * d, max(2, z * w)
        art.capsule(s, c, (x0, y0), (x0 + d0, y0), lw)
        art.capsule(s, c, (x0 + d0, y0), (x0, y0 + d0), lw)
        art.capsule(s, c, (x0, y0 + d0), (x0 + d0, y0 + d0), lw)


def _icon_rest(s: pygame.Surface, z: float, c: art.Color) -> None:
    """Resting in the dark: the screen with a moon on it."""
    pygame.draw.rect(s, c, pygame.Rect(z * 0.04, z * 0.14, z * 0.92, z * 0.66), border_radius=int(z * 0.14))
    pygame.draw.circle(s, _HOLE, (z * 0.48, z * 0.48), z * 0.22)
    pygame.draw.circle(s, c, (z * 0.6, z * 0.4), z * 0.2)
    art.capsule(s, c, (z * 0.34, z * 0.92), (z * 0.66, z * 0.92), z * 0.08)


def _icon_mic(s: pygame.Surface, z: float, c: art.Color) -> None:
    art.capsule(s, c, (z * 0.5, z * 0.2), (z * 0.5, z * 0.5), z * 0.26)
    lw = max(2, int(z * 0.08))
    pygame.draw.arc(s, c, pygame.Rect(z * 0.2, z * 0.2, z * 0.6, z * 0.56), math.pi, math.tau, lw)
    art.capsule(s, c, (z * 0.5, z * 0.76), (z * 0.5, z * 0.9), z * 0.08)
    art.capsule(s, c, (z * 0.34, z * 0.92), (z * 0.66, z * 0.92), z * 0.08)


def _icon_bubble(s: pygame.Surface, z: float, c: art.Color) -> None:
    """The wake word: a speech bubble."""
    pygame.draw.rect(s, c, pygame.Rect(z * 0.06, z * 0.12, z * 0.88, z * 0.58), border_radius=int(z * 0.22))
    pygame.draw.polygon(s, c, [(z * 0.24, z * 0.64), (z * 0.2, z * 0.92), (z * 0.5, z * 0.66)])
    for x in (0.3, 0.5, 0.7):
        pygame.draw.circle(s, _HOLE, (z * x, z * 0.41), z * 0.065)


def _icon_lens(s: pygame.Surface, z: float, c: art.Color) -> None:
    """The camera: its lens."""
    pygame.draw.circle(s, c, (z / 2, z / 2), z * 0.44)
    pygame.draw.circle(s, _HOLE, (z / 2, z / 2), z * 0.3)
    pygame.draw.circle(s, c, (z / 2, z / 2), z * 0.19)
    pygame.draw.circle(s, _HOLE, (z * 0.43, z * 0.43), z * 0.06)


def _icon_eye(s: pygame.Surface, z: float, c: art.Color) -> None:
    pygame.draw.ellipse(s, c, pygame.Rect(z * 0.04, z * 0.24, z * 0.92, z * 0.52))
    pygame.draw.circle(s, _HOLE, (z / 2, z / 2), z * 0.2)
    pygame.draw.circle(s, c, (z / 2, z / 2), z * 0.11)


def _icon_bell(s: pygame.Surface, z: float, c: art.Color) -> None:
    pygame.draw.circle(s, c, (z / 2, z * 0.42), z * 0.3)
    pygame.draw.rect(s, c, pygame.Rect(z * 0.2, z * 0.42, z * 0.6, z * 0.3))
    art.capsule(s, c, (z * 0.12, z * 0.74), (z * 0.88, z * 0.74), z * 0.1)
    pygame.draw.circle(s, c, (z / 2, z * 0.9), z * 0.09)
    pygame.draw.circle(s, c, (z / 2, z * 0.1), z * 0.07)


def _icon_low(s: pygame.Surface, z: float, c: art.Color) -> None:
    """Battery warnings: a battery with a little left in it."""
    body = pygame.Rect(z * 0.04, z * 0.26, z * 0.8, z * 0.48)
    pygame.draw.rect(s, c, body, border_radius=int(z * 0.1))
    pygame.draw.rect(s, c, pygame.Rect(z * 0.84, z * 0.4, z * 0.1, z * 0.2), border_radius=int(z * 0.04))
    inner = body.inflate(-z * 0.14, -z * 0.14)
    pygame.draw.rect(s, _HOLE, pygame.Rect(inner.x + inner.w * 0.34, inner.y, inner.w * 0.66, inner.h),
                     border_radius=int(z * 0.04))


def _icon_baby(s: pygame.Surface, z: float, c: art.Color) -> None:
    """The baby camera: a little face with a curl."""
    pygame.draw.circle(s, c, (z / 2, z * 0.56), z * 0.38)
    pygame.draw.arc(s, c, pygame.Rect(z * 0.4, z * 0.02, z * 0.26, z * 0.26), math.pi * 0.2, math.pi * 1.5,
                    max(2, int(z * 0.08)))
    for x in (0.37, 0.63):
        pygame.draw.circle(s, _HOLE, (z * x, z * 0.52), z * 0.055)
    pygame.draw.arc(s, _HOLE, pygame.Rect(z * 0.38, z * 0.5, z * 0.24, z * 0.24), math.pi * 1.15, math.pi * 1.85,
                    max(2, int(z * 0.06)))


def _icon_door(s: pygame.Surface, z: float, c: art.Color) -> None:
    pygame.draw.rect(s, c, pygame.Rect(z * 0.22, z * 0.06, z * 0.56, z * 0.84), border_radius=int(z * 0.08))
    pygame.draw.circle(s, _HOLE, (z * 0.64, z * 0.5), z * 0.06)
    art.capsule(s, c, (z * 0.08, z * 0.92), (z * 0.92, z * 0.92), z * 0.08)


def _icon_cctv(s: pygame.Surface, z: float, c: art.Color) -> None:
    """A home camera: a security camera on its arm."""
    pygame.draw.polygon(s, c, [(z * 0.1, z * 0.2), (z * 0.78, z * 0.2), (z * 0.9, z * 0.34), (z * 0.78, z * 0.5),
                               (z * 0.1, z * 0.5)])
    pygame.draw.circle(s, _HOLE, (z * 0.74, z * 0.35), z * 0.07)
    art.capsule(s, c, (z * 0.42, z * 0.5), (z * 0.42, z * 0.78), z * 0.07)
    art.capsule(s, c, (z * 0.22, z * 0.84), (z * 0.62, z * 0.84), z * 0.08)


def _icon_picture(s: pygame.Surface, z: float, c: art.Color) -> None:
    """The gallery: a picture of hills and a sun."""
    pygame.draw.rect(s, c, pygame.Rect(z * 0.04, z * 0.14, z * 0.92, z * 0.72), border_radius=int(z * 0.14))
    pygame.draw.circle(s, _HOLE, (z * 0.3, z * 0.36), z * 0.09)
    pygame.draw.polygon(s, _HOLE, [(z * 0.14, z * 0.74), (z * 0.4, z * 0.46), (z * 0.54, z * 0.6),
                                   (z * 0.68, z * 0.42), (z * 0.88, z * 0.74)])


def _icon_photo(s: pygame.Surface, z: float, c: art.Color) -> None:
    """A photo: a camera."""
    pygame.draw.rect(s, c, pygame.Rect(z * 0.04, z * 0.26, z * 0.92, z * 0.6), border_radius=int(z * 0.14))
    pygame.draw.rect(s, c, pygame.Rect(z * 0.32, z * 0.12, z * 0.36, z * 0.24), border_radius=int(z * 0.07))
    pygame.draw.circle(s, _HOLE, (z / 2, z * 0.56), z * 0.2)
    pygame.draw.circle(s, c, (z / 2, z * 0.56), z * 0.1)


def _icon_film(s: pygame.Surface, z: float, c: art.Color) -> None:
    """A video: a frame with a play triangle."""
    pygame.draw.rect(s, c, pygame.Rect(z * 0.04, z * 0.16, z * 0.92, z * 0.68), border_radius=int(z * 0.14))
    pygame.draw.polygon(s, _HOLE, [(z * 0.4, z * 0.33), (z * 0.4, z * 0.67), (z * 0.68, z * 0.5)])


def _icon_phone(s: pygame.Surface, z: float, c: art.Color) -> None:
    pygame.draw.rect(s, c, pygame.Rect(z * 0.24, z * 0.04, z * 0.52, z * 0.92), border_radius=int(z * 0.12))
    pygame.draw.rect(s, _HOLE, pygame.Rect(z * 0.31, z * 0.14, z * 0.38, z * 0.6), border_radius=int(z * 0.04))
    pygame.draw.circle(s, _HOLE, (z / 2, z * 0.85), z * 0.045)


def _icon_android(s: pygame.Surface, z: float, c: art.Color) -> None:
    """Android: the little green robot's head."""
    pygame.draw.circle(s, c, (z / 2, z * 0.62), z * 0.42)
    pygame.draw.rect(s, _HOLE, pygame.Rect(0, z * 0.64, z, z * 0.4))
    for x, dx in ((0.3, -0.1), (0.7, 0.1)):
        art.capsule(s, c, (z * x, z * 0.3), (z * (x + dx), z * 0.1), z * 0.07)
        pygame.draw.circle(s, _HOLE, (z * (0.5 + (x - 0.5) * 0.9), z * 0.44), z * 0.055)
    pygame.draw.rect(s, c, pygame.Rect(z * 0.08, z * 0.7, z * 0.84, z * 0.2), border_radius=int(z * 0.08))


def _icon_clock(s: pygame.Surface, z: float, c: art.Color) -> None:
    pygame.draw.circle(s, c, (z / 2, z / 2), z * 0.45)
    art.capsule(s, _HOLE, (z / 2, z / 2), (z / 2, z * 0.22), z * 0.09)
    art.capsule(s, _HOLE, (z / 2, z / 2), (z * 0.7, z * 0.6), z * 0.09)


def _icon_stop(s: pygame.Surface, z: float, c: art.Color) -> None:
    """Stop: an eight-sided sign with a bar."""
    pts = [(z / 2 + math.cos(math.pi / 8 + i * math.pi / 4) * z * 0.48,
            z / 2 + math.sin(math.pi / 8 + i * math.pi / 4) * z * 0.48) for i in range(8)]
    pygame.draw.polygon(s, c, pts)
    art.capsule(s, _HOLE, (z * 0.28, z / 2), (z * 0.72, z / 2), z * 0.14)


def _icon_wheel(s: pygame.Surface, z: float, c: art.Color) -> None:
    """The motors: a wheel with spokes."""
    pygame.draw.circle(s, c, (z / 2, z / 2), z * 0.46, max(2, int(z * 0.14)))
    pygame.draw.circle(s, c, (z / 2, z / 2), z * 0.13)
    for i in range(3):
        a = math.pi / 2 + i * math.tau / 3
        art.capsule(s, c, (z / 2, z / 2), (z / 2 + math.cos(a) * z * 0.36, z / 2 + math.sin(a) * z * 0.36), z * 0.08)


def _icon_eyes(s: pygame.Surface, z: float, c: art.Color) -> None:
    """Test the screen: LittleBot's two eyes."""
    for x in (0.08, 0.56):
        pygame.draw.rect(s, c, pygame.Rect(z * x, z * 0.2, z * 0.36, z * 0.6), border_radius=int(z * 0.16))
        pygame.draw.circle(s, _HOLE, (z * (x + 0.24), z * 0.38), z * 0.07)


def _icon_restart(s: pygame.Surface, z: float, c: art.Color) -> None:
    lw = max(2, int(z * 0.11))
    pygame.draw.arc(s, c, pygame.Rect(z * 0.12, z * 0.12, z * 0.76, z * 0.76), math.radians(40), math.radians(330), lw)
    a = math.radians(40)
    px, py = z / 2 + math.cos(a) * z * 0.33, z / 2 - math.sin(a) * z * 0.33
    d = z * 0.2
    pygame.draw.polygon(s, c, [(px + d * 0.7, py - d * 1.05), (px + d * 0.75, py + d * 0.55),
                               (px - d * 0.85, py + d * 0.1)])


def _icon_power(s: pygame.Surface, z: float, c: art.Color) -> None:
    lw = max(2, int(z * 0.11))
    pygame.draw.arc(s, c, pygame.Rect(z * 0.12, z * 0.16, z * 0.76, z * 0.76), math.radians(125), math.radians(415), lw)
    art.capsule(s, c, (z / 2, z * 0.08), (z / 2, z * 0.5), z * 0.11)


_ICONS: dict[str, Callable[[pygame.Surface, float, art.Color], None]] = {
    "settings": _icon_gear, "apps": _icon_grid, "games": _icon_pad, "robot": _icon_robot, "about": _icon_info,
    "close": _icon_close, "minus": _icon_minus, "plus": _icon_plus,
    "vol": _icon_speaker, "bright": _icon_sun, "dark": _icon_moon, "flip": _icon_flip, "cards": _icon_card,
    "sleep": _icon_sleep, "doze": _icon_zzz, "rest": _icon_rest, "mic": _icon_mic, "wake": _icon_bubble,
    "camera": _icon_lens, "follow": _icon_eye, "lowbat": _icon_low, "door": _icon_bell,
    "nanit": _icon_baby, "doorcam": _icon_door, "homecams": _icon_cctv, "gallery": _icon_picture,
    "photo": _icon_photo,
    "video": _icon_film, "always": _icon_record, "clip": _icon_save, "whatsapp": _icon_call,
    "iphone": _icon_phone, "phone": _icon_phone, "android": _icon_android, "glance": _icon_clock,
    "stop": _icon_stop, "motors": _icon_wheel, "dashboard": _icon_globe, "software": _icon_info,
    "demo": _icon_eyes, "restart": _icon_restart, "poweroff": _icon_power, "hold": _icon_hold,
}


# ---------------------------------------------------------------- building
async def _build(spec: dict[str, Any], ctx: Any, host: Any) -> Card | None:
    games = getattr(ctx, "games", None)
    catalog = list(GAMES)
    if games is not None and getattr(games, "catalog", None):
        catalog = list(games.catalog.values())
    return SettingsCard(spec, host, link=RobotLink(ctx), games=pick(catalog, "all", None))


register(CardType(
    kind=KIND,
    description="LittleBot's own settings panel for a grown-up at the robot (opened by holding a finger on the "
                f"screen for {HOLD_WORDS}): volume, brightness, dark mode, the cameras and apps that can open on "
                "the screen, the games, the dashboard's address.",
    fields={"tab": {"type": "string", "enum": list(TABS), "description": "Which tab opens (default settings)"}},
    build=_build,
    actions={"tab": "open a tab: {name: \"settings\" | \"apps\" | \"games\" | \"robot\"}",
             "scroll": "scroll the open tab: {direction: \"down\" | \"up\"}"},
    offered=False,
))

SAMPLES: list[dict[str, Any]] = [{"card": KIND}, {"card": KIND, "tab": "apps"}, {"card": KIND, "tab": "games"},
                                 {"card": KIND, "tab": "robot"}]

__all__ = ["KIND", "SAMPLES", "Control", "Feature", "RobotLink", "SettingsCard", "next_rest", "rest_name",
           "screen_words", "step_level"]
