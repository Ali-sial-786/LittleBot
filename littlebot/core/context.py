"""Dependency-injection container passed to every subsystem factory.

Each subsystem package exposes ``create_service(ctx: RobotContext)`` returning
an object that implements its protocol (core/interfaces.py) and, if it has a
lifecycle, the ``Service`` base class. The composition root (app/robot.py)
creates them in dependency order and stores them back on the context, so later
subsystems can use earlier ones (e.g. activities use face + audio + motion).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from littlebot.core import backup
from littlebot.core.arbiter import ResourceArbiter
from littlebot.core.clock import Clock
from littlebot.core.config import LittleBotConfig, load_config
from littlebot.core.events import EventBus
from littlebot.core.interfaces import (
    ActivityAPI, AudioAPI, FaceAPI, MediaAPI, MotionAPI, SystemMonitorAPI, VisionAPI,
)
from littlebot.core.runtime import AsyncRuntime
from littlebot.core.settings import Settings, build_defaults, link_config
from littlebot.core.state import StateManager
from littlebot.core.storage import Database
from littlebot.safety.policy import AgePolicy
from littlebot.safety.privacy import PrivacyManager


@dataclass
class RobotContext:
    config: LittleBotConfig
    bus: EventBus
    state: StateManager
    arbiter: ResourceArbiter
    db: Database
    settings: Settings
    privacy: PrivacyManager
    clock: Clock
    monitor: SystemMonitorAPI
    runtime: AsyncRuntime | None = None
    face: FaceAPI | None = None
    audio: AudioAPI | None = None
    vision: VisionAPI | None = None
    motion: MotionAPI | None = None
    media: MediaAPI | None = None
    activities: ActivityAPI | None = None
    games: Any = None  # on-screen games (littlebot.games.service.GamesService)
    screens: Any = None  # info cards over the face (littlebot.screens.service.ScreenService)
    browser: Any = None  # Google on the screen when a grown-up asks (littlebot.browser.service.BrowserView)
    mirror: Any = None  # a phone's screen on the screen when asked (littlebot.mirror.service.MirrorService)
    nanit: Any = None  # the Nanit baby camera on the screen when asked (littlebot.nanit.service.NanitService)
    homecams: Any = None  # home cameras (RTSP) on the screen when asked (littlebot.homecams.service.HomeCamService)
    android: Any = None  # Android (Waydroid) while it's on the screen (littlebot.android.service.AndroidService)
    calls: Any = None  # video calls through WhatsApp Web (littlebot.calls.service.CallsService)
    capture: Any = None  # photos and videos by voice, the gallery (littlebot.capture.service.CaptureService)
    doorcam: Any = None  # the Aosu door camera through a mirrored phone (littlebot.doorcam.service.DoorCameraService)
    live: Any = None  # live voice (littlebot.chatgpt.live.LiveVoiceService)
    wake: Any = None  # wake word, "Hey LittleBot" (littlebot.audio.wakeword.WakeWordService)
    voices: Any = None  # the family's voices, opt-in (littlebot.voices.service.VoiceRecognition; get_voices(ctx))
    power: Any = None  # the battery, when a monitor is fitted (littlebot.power.service.PowerService)
    skills: Any = None  # memory, reminders, lists, briefings, smart home, voice games ... (littlebot.skills.hub.SkillHub)
    assistant: Any = None  # the fast voice pipeline (littlebot.assistant.service.AssistantService)
    backup: Any = None  # daily copies of the settings (littlebot.core.backup.Backups)
    night: Any = None  # quieter and darker at night (littlebot.core.night.NightTime)
    health: Any = None  # what is wrong with LittleBot itself (littlebot.core.health.Health)
    extras: dict[str, Any] = field(default_factory=dict)

    def age_policy(self) -> AgePolicy:
        return AgePolicy(
            self.settings.child_age_months(),
            min_age_months_for_video=self.config.media.min_age_months_for_video,
            min_age_months_for_cloud_ai=self.config.ai.min_age_months_for_cloud,
        )


def build_core_context(
    config: LittleBotConfig | None = None,
    *,
    db_path: str | Path | None = None,
    monitor: SystemMonitorAPI | None = None,
) -> RobotContext:
    """Create the core (non-subsystem) part of the context."""
    cfg = config or load_config()
    bus = EventBus()
    healed = None
    if db_path is None:
        db_path = cfg.data_path / "littlebot.db"
        healed = backup.heal(db_path, backup.folder_of(cfg.data_path))  # damaged by a power cut: repaired, or a copy
    db = Database(db_path)
    settings = Settings(db, bus, build_defaults(cfg))
    link_config(settings, cfg, bus)  # the voice and its models chosen on the dashboard
    if monitor is None:
        from littlebot.hardware.system import SystemMonitor

        monitor = SystemMonitor()
    return RobotContext(
        config=cfg,
        bus=bus,
        state=StateManager(bus),
        arbiter=ResourceArbiter(),
        db=db,
        settings=settings,
        privacy=PrivacyManager(settings, bus, offline=cfg.is_offline),
        clock=Clock(cfg.activities.time_scale),
        monitor=monitor,
        extras={"database_healed": healed} if healed else {},
    )
