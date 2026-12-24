"""Parent-editable runtime settings, persisted in SQLite.

Static config (YAML) supplies defaults; anything a parent changes from the
dashboard is stored here and survives restarts. Every change publishes
``settings.changed`` so modules can react immediately (e.g. camera off).

Keys are dotted strings. Known keys and their defaults are registered in
``DEFAULTS``; unknown keys are rejected so typos cannot silently create
settings.

A few settings stand in for a config value (``CONFIG_OVERRIDES``: the voice
pipeline's services and models, chosen on the Assistant page, and whom
LittleBot listens to, chosen under Who's who on the Profile page): the config
file's value is their default, and ``link_config`` copies the dashboard's
choice into the config at start-up and whenever it changes, so every reader of
the config uses it. ``reset`` puts the config file's value back.
"""

from __future__ import annotations

import copy
import datetime as _dt
import logging
import sqlite3
import threading
from typing import Any, Callable

from pydantic import ValidationError

from littlebot.core.config import LittleBotConfig
from littlebot.core.events import Event, EventBus, Topics
from littlebot.core.storage import Database

log = logging.getLogger(__name__)

_PREFIX = "setting:"

# Whose words count, and whether somebody new is asked for their name (docs/VOICES.md): looked at when a conversation
# starts, nothing is made from them
LISTENING: dict[str, tuple[str, str]] = {
    "assistant.listen_to": ("assistant", "listen_to"),
    "assistant.ask_names": ("assistant", "ask_names"),
}
# setting -> (config section, field): what listens, compares, thinks and speaks (docs/ASSISTANT_SPEECH.md)
CONFIG_OVERRIDES: dict[str, tuple[str, str]] = {
    **LISTENING,
    "assistant.pipeline": ("assistant", "pipeline"),
    "assistant.stt": ("assistant", "stt"),
    "assistant.stt_shadow": ("assistant", "stt_shadow"),
    "assistant.log_words": ("assistant", "log_words"),
    "assistant.tts": ("assistant", "tts"),
    "assistant.cartesia_voice": ("assistant", "cartesia_voice"),
    "assistant.deep_model": ("assistant", "deep_model"),
    "claude.model": ("claude", "model"),
}


def build_defaults(cfg: LittleBotConfig) -> dict[str, Any]:
    return {
        # the voice pipeline's services and models: the config file's, until changed on the dashboard
        **{key: copy.deepcopy(getattr(getattr(cfg, section), name))
           for key, (section, name) in CONFIG_OVERRIDES.items()},
        # privacy
        "privacy.camera_enabled": cfg.privacy.camera_enabled,
        "privacy.microphone_enabled": cfg.privacy.microphone_enabled,
        "privacy.cloud_enabled": cfg.privacy.cloud_enabled and not cfg.is_offline,
        "privacy.record_history": cfg.activities.record_history,
        # Let ChatGPT see one still photo when someone asks a question that needs it. Off until a
        # parent opts in; also needs the camera and cloud switches (never in offline mode).
        "privacy.ai_camera_enabled": False,
        # Recognise the family members a parent added (littlebot/vision/faces.py), on the robot. Off until a
        # parent opts in; also needs the camera switch.
        "privacy.face_recognition_enabled": False,
        # Recognise the voices of the family members a parent added (littlebot/voices/), on the robot: only
        # voiceprints are kept, never recordings. Off until a parent opts in; also needs the microphone switch.
        "privacy.voice_recognition_enabled": False,
        # audio
        "audio.volume": cfg.audio.speaker.volume,
        "audio.tts_rate": cfg.audio.tts.rate,
        "audio.input_gain": cfg.audio.microphone.input_gain,
        # wake word: "Hey LittleBot" starts live voice (heard on the robot, offline)
        "wake.enabled": cfg.wake.enabled,
        # the assistant's personality (littlebot/skills/persona.py): warm | witty | calm | concise | playful, or
        # "custom: <text>"; changed by voice ("be more concise") or on the dashboard
        "assistant.persona": cfg.skills.persona,
        # music (littlebot/skills/music.py, spotify.py): where "play some jazz" plays from (auto | spotify | youtube)
        # and the Client ID of the owner's Spotify app (not a secret; the sign-in is in data/spotify_token.json)
        "music.provider": cfg.skills.music_provider,
        "spotify.client_id": cfg.skills.spotify_client_id,
        # heads-ups (littlebot/skills/heads_up.py): LittleBot speaks up by itself (a calendar event soon, rain coming)
        # and tells the phone; changed by voice ("stop telling me about the weather") or here
        "heads_up.enabled": cfg.skills.heads_up,
        "heads_up.calendar_minutes": cfg.skills.heads_up_calendar_minutes,
        "heads_up.weather": cfg.skills.heads_up_weather,
        "heads_up.speaker": True,
        "heads_up.phone": True,  # only once the phone is set up (scripts/setup_phone.py)
        "heads_up.quiet_hours": cfg.skills.heads_up_quiet_hours,
        # whose each calendar is (littlebot/skills/agenda.py): {"<account>:<calendar id>" or "<account>": person id,
        # 0 = the whole family}; a calendar not listed is its account's person's (or named after someone)
        "calendar.owners": {},
        # door and camera alerts (littlebot/skills/doorbell.py): what is said out loud (doorbell, person, package,
        # motion, vehicle, animal, other), and whether a doorbell press is said in quiet hours / asleep too
        "doorbell.enabled": True,
        "doorbell.events": ["doorbell", "person", "package"],
        "doorbell.at_night": True,
        # what LittleBot's ears measured about its microphone and speaker, in conversations (littlebot/chatgpt/
        # full_duplex.py) and between them (littlebot/audio/ears_input.py): numbers only (how long sound takes from
        # one to the other, how loud people here talk), no sound
        "audio.ears_calls": {},
        "audio.ears_between": {},
        "audio.hearing_test": {},  # the last hearing test's result (littlebot/audio/hearing_test.py)
        # ai
        # (the old push-to-talk voice's ai.provider, ai.max_requests_* and ai.daily_budget_usd are gone: a value still
        # stored for one is ignored when the settings load)
        "ai.enabled": False,  # the cloud speech voice for spoken lines (audio/service.py), parent must opt in
        "ai.max_words": cfg.ai.max_words,  # the longest answer for a child (the AI voice's prompt)
        "ai.share_child_name": cfg.ai.share_child_name,  # send nickname to cloud AI only with opt-in
        # media
        "media.enabled": True,
        "media.volume": cfg.media.default_volume,
        "media.session_limit_minutes": cfg.media.session_limit_minutes,
        "media.daily_limit_minutes": cfg.media.daily_limit_minutes,
        "media.allow_under_min_age": False,  # explicit parent authorisation for <18 months
        # vision
        "vision.follow_faces": True,
        "vision.gestures_enabled": cfg.vision.gestures_enabled,
        # motion
        "motion.physical_armed": False,  # never persisted as True across restarts (see Settings.load)
        # face
        "face.expression_default": "neutral",
        # screen brightness 0.15..1 (a left-edge swipe on the face; littlebot/face/edge_controls.py)
        "display.brightness": 1.0,
        # the screen's look: "light" (the pink face) or "dark" (glowing eyes on a night-blue face, dark cards);
        # "dark mode" / "light mode" by voice, or on the robot's own settings screen (a long hold)
        "display.theme": "light",
        # the picture turned round (180 degrees) for a screen mounted upside down; normal otherwise
        "display.flipped": False,
        # the idle face dozes (droopy eyes, a "zzz") when nothing is happening; only a look, the robot stays
        # awake and listening (littlebot/face/doze.py). Someone walking in wakes it for a while.
        "face.doze_enabled": True,
        "face.doze_after_seconds": 30,
        "face.awake_on_arrival_seconds": 20,
        # ... and after a longer quiet spell the screen goes dark to save the battery (the wake word, a touch or
        # someone walking in lights it again); 0 = never
        "face.screen_off_after_seconds": 180,
        # what "dark" means then: "dark" = the face stays on, in the dark colours and asleep (the 7" panel shows a
        # bright blue "No Signal" page when its signal is cut, so that saves nothing and wakes the room);
        # "off" = the screen's signal is switched off (for a panel that then really sleeps)
        "face.screen_rest": "dark",
        # night time: quieter and darker between two times of the day (littlebot/core/night.py). day: what the volumes
        # and the brightness were before the night, kept until morning
        "night.enabled": False,
        "night.start": "19:30",
        "night.end": "06:30",
        "night.volume": 0.25,
        "night.brightness": 0.3,
        "night.day": {},
        # system
        "system.sleep_after_idle_minutes": cfg.system.sleep_after_idle_minutes,
        # live information (littlebot/info): the weather's home place as the parent chose it on the
        # dashboard ({} = config ``info.location``, else from the internet connection), and the units
        "info.location": {},
        "info.units": cfg.info.units,
        # traffic (littlebot/info/traffic.py): the places the parent saved on the dashboard, name -> address
        # ({"work": "100 King Street West, Toronto"}); "home" here is a more exact start than the weather's town.
        # Addresses stay on the robot: only the names are ever given to the AI.
        "traffic.places": {},
        # info cards on the screen during voice chats (littlebot/screens), and whether they may show
        # pictures from the internet (strict safe search, never kept)
        "screens.enabled": True,
        "screens.web_pictures": True,
        # the browser view: Google (SafeSearch on) on the screen when a grown-up explicitly asks (littlebot/browser)
        "browser.enabled": True,
        # ... and whether it keeps its cookies (Google's "you're a person"), history and cache between searches
        # (data/browser-profile); off: a fresh browser that is deleted afterwards
        "browser.keep_signins": False,
        # phone screen mirroring (littlebot/mirror): an iPhone (AirPlay) or Android phone (scrcpy) on the screen when
        # asked; and the Android phones paired on the dashboard ([{guid, address, name, paired_at}]: no secrets,
        # adb keeps its own keys in ~/.android)
        "mirror.enabled": True,
        "mirror.android_phones": [],
        # the Nanit baby camera on the screen when asked (littlebot/nanit), and whether its sound plays
        "nanit.enabled": True,
        "nanit.sound": cfg.nanit.sound,
        # home cameras (RTSP, littlebot/homecams) on the screen when asked, and whether their sound plays
        "homecams.enabled": True,
        "homecams.sound": cfg.homecams.sound,
        # photos and videos by voice (littlebot/capture): the parent's switch, and the room's sound in videos
        "capture.enabled": True,
        "capture.video_sound": cfg.capture.video_sound,
        # "always recording" (littlebot/capture/buffer.py): the last few minutes of video kept in RAM, saved only
        # when asked ("save that"). auto: while plugged in; on: on the battery too (until it is low, then back to
        # auto); off. ``capture.buffer_enabled: false`` in the config switches it off whatever this says.
        "capture.always_recording": "auto",
        # Android (Waydroid) on the screen when asked (littlebot/android): the parent's switch
        "android.enabled": True,
        # video calls through WhatsApp Web (littlebot/calls): the parent's switch; who can be called (the name as it
        # is said -> the name as it appears in WhatsApp); and LittleBot's cover over WhatsApp's page, so the chats
        # never show on the robot's screen (only the QR code and a call do)
        "calls.enabled": True,
        "calls.contacts": dict(cfg.calls.contacts),
        "calls.hide_chats": True,
        # the Aosu door camera on the screen (littlebot/doorcam): LittleBot opens the Aosu app on a paired Android
        # phone and mirrors it, so it is off until a parent switches it on; whether a door alert opens it by itself
        # and for which kinds; which paired phone has the app ("" = the one that answers: its guid or address); and
        # the camera's name in the app to open when none is named ("" = the app as it opens)
        "door_camera.enabled": False,
        "door_camera.auto": True,
        "door_camera.auto_events": ["doorbell", "person", "package"],
        "door_camera.phone": "",
        "door_camera.camera": "",
        # fast decision models (littlebot/decide): the provider (off | jev | openai | claude) and each feature's mode
        # (off | shadow | on); {} = the config's decide.modes / decide.default_mode
        "decide.provider": cfg.decide.provider,
        "decide.modes": {},
        "decide.log_context": cfg.decide.log_context,  # each logged decision also says what was heard / recognised
        # the battery (littlebot/power; only used while a battery monitor is fitted): when LittleBot says it needs
        # charging (and whether it says it out loud), and when it says goodbye and shuts down cleanly
        "power.low_percent": cfg.power.low_percent,
        "power.critical_percent": cfg.power.critical_percent,
        "power.announce_low": True,
        "power.shutdown_when_empty": True,
        # child profile (minimum necessary information; all optional)
        "profile": {
            "nickname": "",
            "birth_month": "",  # "YYYY-MM"
            "age_months": None,  # manual override when birth month not given
            "language": "en",
            "favourite_animals": [],
            "favourite_songs": [],
            "interests": [],
            "remembered": [],  # what a grown-up asked the voice chat to remember (littlebot/brain/remembered.py)
            "activity_preferences": {},  # {activity_id: {"enabled": bool, "favourite": bool}}
        },
    }


# Settings that are deliberately reset to default at every start.
_NON_PERSISTENT = {"motion.physical_armed"}


def theme_value(value: Any) -> str:
    """``display.theme``: "light" or "dark" ("night", "on" / True mean dark)."""
    v = str(value).strip().lower() if not isinstance(value, bool) else ("dark" if value else "light")
    if v in ("dark", "night", "on", "true", "1"):
        return "dark"
    if v in ("light", "day", "off", "false", "0", "normal"):
        return "light"
    raise ValueError(f"display.theme must be light or dark, not {value!r}")


def flag_value(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    v = str(value).strip().lower()
    if v in ("1", "true", "yes", "on"):
        return True
    if v in ("0", "false", "no", "off"):
        return False
    raise ValueError(f"expected true or false, not {value!r}")


ALWAYS_RECORDING = ("auto", "on", "off")


def always_recording_value(value: Any) -> str:
    """``capture.always_recording``: "auto", "on" or "off" (True / False mean on / off)."""
    v = ("on" if value else "off") if isinstance(value, bool) else str(value).strip().lower()
    v = {"automatic": "auto", "true": "on", "false": "off", "always": "on", "never": "off"}.get(v, v)
    if v not in ALWAYS_RECORDING:
        raise ValueError(f"capture.always_recording must be auto, on or off, not {value!r}")
    return v


BUILTIN_VALIDATORS: dict[str, Callable[[Any], Any]] = {"display.theme": theme_value, "display.flipped": flag_value,
                                                       "capture.always_recording": always_recording_value}


class Settings:
    def __init__(self, db: Database, bus: EventBus, defaults: dict[str, Any]) -> None:
        self._db = db
        self._bus = bus
        self._defaults = copy.deepcopy(defaults)
        self._values: dict[str, Any] = copy.deepcopy(defaults)
        self._lock = threading.RLock()
        self._validators: dict[str, Callable[[Any], Any]] = dict(BUILTIN_VALIDATORS)
        self._unsaved: dict[str, bool] = {}  # what the memory card didn't take; True: a kept value is to go (reset)
        self._why_unsaved = ""
        self._saving = threading.RLock()  # one at a time, and always the value that counts then
        self.load()

    def load(self) -> None:
        stored = self._db.kv_items(_PREFIX)
        with self._lock:
            for full_key, value in stored.items():
                key = full_key[len(_PREFIX):]
                if key in self._defaults and key not in _NON_PERSISTENT:
                    self._values[key] = value

    def register_validator(self, key: str, fn: Callable[[Any], Any]) -> None:
        """fn(value) -> cleaned value, or raise ValueError."""
        self._validators[key] = fn

    def get(self, key: str, default: Any = None) -> Any:
        with self._lock:
            if key in self._values:
                return copy.deepcopy(self._values[key])
        return default

    def set(self, key: str, value: Any, *, source: str = "", store: bool = True) -> Any:
        if key not in self._defaults:
            raise KeyError(f"unknown setting {key!r}")
        if key in self._validators:
            value = self._validators[key](value)
        else:
            value = _coerce_like(self._defaults[key], value, key)
        with self._lock:
            old = self._values.get(key)
            self._values[key] = copy.deepcopy(value)
        if store and key not in _NON_PERSISTENT:
            self._save(key)
        if old != value:
            self._bus.publish(Topics.SETTINGS_CHANGED, {"key": key, "value": value, "old": old}, source=source or "settings")
        return value

    def _save(self, key: str, *, forget: bool = False) -> None:
        """A memory card that is full, worn out or read-only must not keep a switch from working ("camera off"!): what
        was changed counts, and is saved as soon as it can be (``save_again``; littlebot/core/health.py tells)."""
        with self._saving:
            try:
                if forget:
                    self._db.kv_delete(_PREFIX + key)
                else:
                    self._db.kv_set(_PREFIX + key, self.get(key))
            except sqlite3.ProgrammingError:  # closed: LittleBot is ending
                raise
            except sqlite3.DatabaseError as e:
                if not self._unsaved:
                    log.error("settings can't be saved (%s): what is changed now counts only until the next start", e)
                self._unsaved[key], self._why_unsaved = forget, str(e)
            else:
                self._unsaved.pop(key, None)

    def save_again(self) -> str | None:
        """Try to save what couldn't be saved. None: everything is; else why not."""
        with self._saving:
            waiting = dict(self._unsaved)
            for key, forget in waiting.items():
                self._save(key, forget=forget)
            if self._unsaved:
                return self._why_unsaved
        if waiting:
            log.info("settings: what couldn't be saved is saved now (%d)", len(waiting))
        return None

    def update(self, values: dict[str, Any], *, source: str = "") -> dict[str, Any]:
        return {k: self.set(k, v, source=source) for k, v in values.items()}

    def reset(self, key: str, *, source: str = "") -> Any:
        """Back to the default, and nothing kept: a later start uses the config's value again."""
        self._save(key, forget=True)
        return self.set(key, copy.deepcopy(self._defaults[key]), source=source, store=False)

    def is_stored(self, key: str) -> bool:
        """Whether ``key`` was changed (and kept) rather than left at its default."""
        missing = object()
        if (forget := self._unsaved.get(key)) is not None:
            return not forget
        return self._db.kv_get(_PREFIX + key, missing) is not missing

    def all(self) -> dict[str, Any]:
        with self._lock:
            return copy.deepcopy(self._values)

    def defaults(self) -> dict[str, Any]:
        return copy.deepcopy(self._defaults)

    # -- convenience --------------------------------------------------------
    def child_age_months(self, today: _dt.date | None = None) -> int | None:
        return age_months_from_profile(self.get("profile") or {}, today)


def link_config(settings: Settings, cfg: LittleBotConfig, bus: EventBus) -> list[str]:
    """``CONFIG_OVERRIDES`` into ``cfg``: each is checked as the config checks it (an "assistant.stt" of
    ["siri"] is refused like the YAML would be), the kept choices are copied in now and every change later.
    Returns the keys whose kept choice is used instead of the config file's (for the start-up log)."""

    def checker(section: str, name: str) -> Callable[[Any], Any]:
        def check(value: Any) -> Any:
            trial = getattr(cfg, section).model_copy()
            try:
                setattr(trial, name, value)
            except ValidationError as e:
                errs = e.errors(include_input=False, include_url=False)
                raise ValueError(f"{section}.{name}: {errs[0]['msg'] if errs else 'invalid value'}") from None
            return copy.deepcopy(getattr(trial, name))
        return check

    def apply(key: str, value: Any) -> bool:
        section, name = CONFIG_OVERRIDES[key]
        try:
            setattr(getattr(cfg, section), name, copy.deepcopy(value))
        except ValidationError:  # a choice kept by an older LittleBot that this one no longer has
            log.warning("settings: the dashboard's %s no longer fits; the config file's is used", key)
            return False
        return True

    def on_change(event: Event) -> None:
        key = event.get("key")
        if key in CONFIG_OVERRIDES:
            apply(key, event.get("value"))

    used: list[str] = []
    for key, (section, name) in CONFIG_OVERRIDES.items():
        settings.register_validator(key, checker(section, name))
        if settings.is_stored(key) and settings.get(key) != getattr(getattr(cfg, section), name):
            if apply(key, settings.get(key)):
                used.append(key)
            else:
                settings.reset(key)
    bus.subscribe(Topics.SETTINGS_CHANGED, on_change)
    if used:
        log.info("settings: the dashboard's choices are used instead of the config file's: %s", ", ".join(used))
    return used


def age_months_from_profile(profile: dict[str, Any], today: _dt.date | None = None) -> int | None:
    if profile.get("age_months") not in (None, ""):
        try:
            return max(0, int(profile["age_months"]))
        except (TypeError, ValueError):
            pass
    bm = profile.get("birth_month") or ""
    try:
        year, month = (int(p) for p in str(bm).split("-")[:2])
    except ValueError:
        return None
    today = today or _dt.date.today()
    months = (today.year - year) * 12 + (today.month - month)
    return max(0, months)


def _coerce_like(default: Any, value: Any, key: str) -> Any:
    if isinstance(default, bool):
        if isinstance(value, str):
            low = value.strip().lower()
            if low in ("1", "true", "yes", "on"):
                return True
            if low in ("0", "false", "no", "off"):
                return False
            raise ValueError(f"{key}: expected boolean")
        return bool(value)
    if isinstance(default, int) and not isinstance(default, bool):
        try:
            return int(value)
        except (TypeError, ValueError) as e:
            raise ValueError(f"{key}: expected integer") from e
    if isinstance(default, float):
        try:
            return float(value)
        except (TypeError, ValueError) as e:
            raise ValueError(f"{key}: expected number") from e
    if isinstance(default, str):
        if not isinstance(value, str):
            raise ValueError(f"{key}: expected text")
        return value
    if isinstance(default, dict):
        if not isinstance(value, dict):
            raise ValueError(f"{key}: expected object")
        merged = copy.deepcopy(default)
        merged.update(value)
        return merged
    return value
