"""Configuration loading for LittleBot.

Layering (later wins):
  1. Built-in defaults (the pydantic models below)
  2. config/default.yaml
  3. config/<mode>.yaml          (simulation | pi | offline)
  4. config/local.yaml           (git-ignored, per-machine overrides)
  5. an explicit --config file
  6. environment variables  LITTLEBOT__<SECTION>__<KEY>=value

Secrets (API keys) are never stored in YAML: they come from the dashboard's
Keys page (data/keys/), the environment or a git-ignored `.env` file
(littlebot/core/keys.py) and are exposed as `SecretStr`.

Runtime, parent-editable settings (privacy toggles, volume, child profile...)
live in the SQLite-backed `Settings` store (core/settings.py), which uses the
values here only as defaults.
"""

from __future__ import annotations

import copy
import enum
import logging
import os
from pathlib import Path
from types import UnionType
from typing import Any, Literal, Union, get_args, get_origin

import yaml
from pydantic import BaseModel, ConfigDict, Field, SecretStr, field_validator, model_validator

from littlebot.core.paths import CONFIG_DIR, PROJECT_ROOT

log = logging.getLogger(__name__)

ENV_PREFIX = "LITTLEBOT__"


class Mode(str, enum.Enum):
    SIMULATION = "simulation"  # desktop, real webcam/mic/speaker if present, mocks otherwise
    PI = "pi"  # Raspberry Pi 5 with USB devices
    OFFLINE = "offline"  # no network, no keys, no devices required


def _choices(annotation: Any) -> tuple[Any, ...]:
    """The words a setting can be (``Literal["auto", "off"]``, also with ``| None``)."""
    kind = get_origin(annotation)
    if kind is Literal:
        return get_args(annotation)
    return tuple(w for part in get_args(annotation) for w in _choices(part)) if kind in (Union, UnionType) else ()


class _Section(BaseModel):
    model_config = ConfigDict(extra="forbid", validate_assignment=True)

    @model_validator(mode="before")
    @classmethod
    def _yaml_words(cls, data: Any) -> Any:
        """YAML reads a bare ``on`` or ``off`` as true or false. Where a setting is one of a few words (``ears: off``),
        the word is meant ("on" without such a choice is the usual "auto"): LittleBot must not refuse to start."""
        if not isinstance(data, dict):
            return data
        meant = {}
        for name, value in data.items():
            if isinstance(value, bool) and name in cls.model_fields:
                choices = _choices(cls.model_fields[name].annotation)
                word = next((w for w in (("on", "auto") if value else ("off",)) if w in choices), None)
                if word is not None and value not in choices:
                    meant[name] = word
        return {**data, **meant} if meant else data


DeviceBackend = Literal["auto", "real", "mock", "none"]


class LoggingConfig(_Section):
    level: str = "INFO"
    format: Literal["console", "json"] = "console"
    file: str | None = None  # relative to data_dir when not absolute
    max_bytes: int = 2_000_000
    backup_count: int = 3


class DisplayConfig(_Section):
    # The screen in pixels: the 7" GeeekPi HDMI panel's 1024x600. Cards and games draw at exactly this size;
    # the face is drawn 320 px tall and as wide as this shape (littlebot/face/frame.py face_size), then scaled.
    width: int = 1024
    height: int = 600
    fps: int = 30
    idle_fps: int = 20  # lower frame rate when nothing is animating, to save CPU
    scale: float = 1.0  # desktop window scale factor (the robot is always 1.0, full screen)
    fullscreen: bool = False
    headless: bool = False  # no window at all (tests, dashboard-only runs)
    show_debug: bool = False
    show_sim_panel: bool = True  # side panel with simulated servos/status (desktop only)
    hide_cursor: bool = False
    tap_reaction: bool = True  # tapping the face makes LittleBot giggle (cause-and-effect play)
    # Screen mode to request from the Wayland compositor before going fullscreen, e.g.
    # "1024x600@60" (None = leave the desktop's mode alone). See docs/DISPLAY_SETUP.md.
    output_mode: str | None = None
    output_name: str = "auto"  # the screen's port: auto = the HDMI port it is plugged into (or e.g. "HDMI-A-1")
    # SDL video driver to prefer, e.g. "wayland" (None = SDL's own choice, which is X11 via
    # Xwayland under labwc). An SDL_VIDEODRIVER environment variable always wins.
    video_driver: str | None = None


class FaceConfig(_Section):
    eye_color: tuple[int, int, int] = (90, 210, 255)
    background_color: tuple[int, int, int] = (255, 214, 228)  # soft light pink (a dark colour gives glowing eyes)
    # the face in dark mode (setting display.theme: "dark"): night blue, the eyes glow
    dark_background_color: tuple[int, int, int] = (10, 14, 30)
    glow: bool = True
    blink_interval: tuple[float, float] = (2.5, 6.0)  # random seconds between blinks
    double_blink_chance: float = 0.18
    idle_gaze: bool = True
    breathing: bool = True
    transition_seconds: float = 0.25
    look_hold_seconds: float = 2.0  # explicit look_at() overrides tracking for this long


class CameraConfig(_Section):
    backend: DeviceBackend = "auto"
    device: int | str = 0  # index or /dev/videoN path
    capture_width: int = 640  # config/default.yaml and pi.yaml ask for 1920x1080
    capture_height: int = 480
    capture_fps: int = 30
    process_width: int = 320  # frames are downscaled to this width before detection
    detect_fps: float = 6.0  # detection rate (CPU budget)
    mirror: bool = True  # camera faces the child: image-right means "look to my right"
    reconnect_seconds: float = 3.0
    # --- added by vision (all optional, defaults keep previous behaviour) ---
    fourcc: str = "MJPG"  # requested pixel format; MJPG keeps USB 2.0 bandwidth low ("" = driver default)
    stall_seconds: float = 3.0  # no frame for this long => treated as disconnected
    # V4L2 buffers: with 1, a frame that arrives while the reader still holds the last one is dropped, so a
    # 30 fps camera gives 15. The reader grabs continuously, so 3 adds no lag.
    buffers: int = 3
    fixture: str | None = None  # dev aid: image / video / directory used instead of a real camera
    mock_face: bool = False  # mock camera draws a slowly moving synthetic face (demos)
    live_view_fps: float = 30.0  # dashboard live view frame rate while watched (1-30; up to capture_fps)
    live_view_width: int = 1920  # dashboard live view picture width (160-1920; 1920 = full 1080p)


class VisionConfig(_Section):
    detector: Literal["haar", "yunet", "none"] = "haar"
    min_face_fraction: float = 0.08  # min face width relative to frame width
    present_after_seconds: float = 0.6  # hysteresis before person.present
    left_after_seconds: float = 3.0  # hysteresis before person.left
    gaze_smoothing: float = 0.35  # 0..1 exponential smoothing factor
    gestures_enabled: bool = False  # experimental wave/motion detection
    # --- added by vision (all optional) ---
    yunet_model: str = "models/face_detection_yunet_2023mar.onnx"  # relative to the project root
    yunet_score_threshold: float = 0.7
    haar_cascade: str | None = None  # explicit cascade XML path; None = search OpenCV / system / models/
    haar_min_neighbors: int = 5  # higher = fewer false positives, more misses
    haar_scale_factor: float = 1.2  # image-pyramid step; 1.1 finds slightly more faces but costs ~2x CPU
    opencv_threads: int = 2  # cv2.setNumThreads for detection (0 = OpenCV default); leaves cores for the UI
    gaze_vertical_offset: float = 0.0  # added to gaze_y (camera mounted above/below the eyes)
    simulated_face_seconds: float = 3.0  # simulate_face() expires unless refreshed
    gesture_fps: float = 10.0  # frame rate for the experimental gesture analyser (when enabled)
    pause_during_media: bool = True  # PLAYING_MEDIA: no frame decoding / detection (video needs the CPU)
    sleep_detect_fps: float = 1.5  # SLEEPING: reduced detection rate (a person can still wake the robot)
    # Recognising family members (littlebot/vision/faces.py; opt-in: privacy.face_recognition_enabled)
    sface_model: str = "models/face_recognition_sface_2021dec.onnx"  # relative to the project root
    face_match_threshold: float = 0.45  # cosine similarity to a person's average sample (SFace's own: 0.363)


class MicrophoneConfig(_Section):
    backend: DeviceBackend = "auto"
    device: int | str | None = None  # None = system default; or name substring
    sample_rate: int = 16000
    channels: int = 1
    input_gain: float = 1.0
    max_record_seconds: float = 8.0
    silence_seconds: float = 1.2  # end of utterance after this much silence
    vad_threshold: float = 0.015  # RMS threshold for "speech" (0..1)


class SpeakerConfig(_Section):
    backend: Literal["auto", "sounddevice", "pygame", "mock", "none"] = "auto"
    device: int | str | None = None
    sample_rate: int = 22050
    volume: float = 0.5  # default volume 0..1
    max_volume: float = 0.8  # hard ceiling so LittleBot is never startlingly loud


class TTSConfig(_Section):
    provider: Literal["auto", "mock", "espeak", "piper", "openai"] = "auto"
    rate: float = 0.9  # speaking-speed multiplier (1.0 = normal)
    pitch: int = 65  # espeak pitch 0..99 (higher sounds younger / friendlier)
    voice: str = "en-us+f3"
    piper_model: str | None = None
    openai_voice: str = "shimmer"
    openai_model: str = "gpt-4o-mini-tts"


class STTConfig(_Section):
    provider: Literal["auto", "mock", "vosk", "openai"] = "auto"
    language: str = "en"
    vosk_model_path: str | None = None
    openai_model: str = "whisper-1"


class AudioConfig(_Section):
    microphone: MicrophoneConfig = Field(default_factory=MicrophoneConfig)
    speaker: SpeakerConfig = Field(default_factory=SpeakerConfig)
    tts: TTSConfig = Field(default_factory=TTSConfig)
    stt: STTConfig = Field(default_factory=STTConfig)
    half_duplex: bool = True  # never listen while speaking (echo prevention), except through LittleBot's own ears
    # LittleBot's own ears (docs/EARS.md): they take what the speaker plays out of the microphone, so people are
    # heard while LittleBot talks, sings or shows a video. auto: in conversations and for the wake word; calls: only
    # in conversations; off: the microphone is shut while LittleBot makes a sound (or as echo_cancel says).
    ears: Literal["auto", "calls", "off"] = "auto"
    # PipeWire's echo-cancelled microphone + speaker (scripts/setup_echo_cancel.sh): auto = use them when both
    # exist (with device: null), on = the same but warn when they're missing, off = always the USB devices.
    echo_cancel: Literal["auto", "on", "off"] = "auto"
    # Also send everything the echo canceller plays to the microphone board's own sound output (nothing is plugged
    # into it), so the ReSpeaker Lite's chip has what is being played to cancel against. An experiment: see
    # scripts/echo_lab.py and docs/ECHO_LAB.md.
    reference_to_mic: bool = False
    post_speech_mute_seconds: float = 0.4  # keep mic muted briefly after speaking
    store_recordings: bool = False  # never store audio unless explicitly enabled


class VoicesConfig(_Section):
    """Recognising the family's voices (littlebot/voices/; opt-in: privacy.voice_recognition_enabled)."""

    # WeSpeaker CAM++ (VoxCeleb, 16 kHz) for sherpa-onnx: scripts/download_models.py voices (28 MB). The fastest
    # sherpa-onnx can load, and more accurate than the ERes2Net before it, which is used while this one isn't
    # downloaded (voices/service.py). The most accurate, about ten times slower:
    # models/wespeaker_en_voxceleb_resnet293_LM.onnx (download_models.py speaker_best).
    model: str = "models/wespeaker_en_voxceleb_CAM++.onnx"  # relative to the project root
    # Listens beside it (3D-Speaker CAM++, 27 MB, from the same script): two models make half as many mistakes. "": only
    # the one above; so it is on a board with little memory (system.memory), and until this one is downloaded.
    second_model: str = "models/3dspeaker_speech_campplus_sv_zh_en_16k-common_advanced.onnx"
    sure: float = 0.9  # how likely (0.6-0.99) it has to be that a voice is somebody's before LittleBot says so
    # With another model than the one above, whose odds weren't measured (voices/likeness.py): the cosine similarity to
    # a person's average voiceprint (plus a margin over the next).
    match_threshold: float = 0.5
    threads: int = 2  # CPU threads for one voiceprint (3 s of speech took 0.04 s with 2 threads on a desktop CPU)


class WakeConfig(_Section):
    """Wake word: saying a phrase starts live voice hands-free (littlebot/audio/wakeword.py).

    Recognised on the robot with Vosk (offline); nothing is sent anywhere until a phrase is heard."""

    enabled: bool = True  # default of the parent's dashboard switch (setting ``wake.enabled``)
    # Words the model knows; "littlebot" is heard as "little bot", "lilbot" as "lil bot". Two-word phrases
    # ("hey bot") trigger by mistake more often (e.g. on "hey but"): remove it here if that happens.
    # "lil bot" / "little bot": the "hey" is sometimes not heard (on the robot, 2026-10-29); like "hey bot" they
    # need short_min_confidence.
    # "hey bot" and "bot" are back by the parent's choice (2026-11-02), knowing the cost: "Hey Bob, can you grab
    # that?" was heard as "hey bot" by two of eleven voices (2026-10-31), and "Hey, but that's mine!" by all eight
    # espeak voices tried (2026-11-02). "bot" alone only counts as the first word after a pause, sure of it (see
    # short_min_confidence), and not while Spotify plays: "But I wanted..." was heard as "bot" at 0.41-0.69, and
    # "Bot, what time is it?" at 0.72-0.83 in American voices (British ones were heard as "bought"). Remove
    # either here if it wakes by mistake.
    # "okay little bot" / "ok littlebot" (a parent asked, 2026-11-11): three words, like "hey little bot".
    phrases: list[str] = Field(default_factory=lambda: ["hey little bot", "hey littlebot", "hey lil bot",
                                                         "okay little bot", "okay lil bot", "lil bot",
                                                         "little bot", "hey bot", "bot"])
    model_path: str = "models/vosk-model-small-en-us-0.15"  # scripts/download_models.py vosk-en
    # Silence after a phrase before the recogniser decides it (null: the model's own 0.5-1.0 s). Measured on the
    # robot (2026-10-31: 48 phrases in the laptop's voices, 77 in eleven OpenAI voices and three styles): 0.25 s
    # heard "hey little bot" 0.51 s after it was said instead of 0.73 s, catching as many (85 of 87) with no more
    # false alarms; 0.15 s was quicker still (0.44 s) but missed one and heard "hey Bob" as "hey bot" once more.
    end_silence_seconds: float | None = Field(default=0.25, ge=0.05, le=2.0)
    # Decide a wake phrase as soon as the words so far hold it, not after their sentence ("hey little bot, what's
    # the weather" was heard 2 s after "bot"). On the robot (2026-10-31, the 77 phrases above): as many caught
    # (55 of 55) and no false alarms (0 of 22), 0.25 s before the speech ended instead of 0.51 s after it.
    early: bool = True
    # per word; higher = fewer false triggers. 0.35: on the robot "hey lil bot" was missed at 0.49 (2026-10-29)
    min_confidence: float = Field(default=0.35, ge=0.0, le=1.0)
    # Two-word phrases ("hey bot") are what triggers by mistake most: they need this word confidence, or
    # a face in front of the camera within short_face_seconds (someone is there, likely talking to it).
    # One-word phrases ("bot") need this confidence whoever is in front of the camera.
    short_min_confidence: float = Field(default=0.7, ge=0.0, le=1.0)
    short_face_seconds: float = Field(default=10.0, ge=0.0)
    # Follow-up: this soon after a chat ended by itself (time limit, quiet, a lost connection; not "goodbye" or
    # "stop"), someone saying a few words while facing the camera starts a new chat without the wake word, and
    # what they said is its first turn (0 = off).
    follow_up_seconds: float = Field(default=8.0, ge=0.0, le=60.0)
    follow_up_words: int = Field(default=2, ge=1, le=10)
    distractors: bool = True  # also offer common words to the recogniser: far fewer false triggers
    cooldown_seconds: float = Field(default=4.0, ge=0.0)  # no new trigger this soon after the last one
    sound: str = "listen"  # earcon played when a phrase is heard
    # "stop", "be quiet" ... said on their own end LittleBot's song, story or ringing timer, without the wake word;
    # a video needs its name ("stop the video", "LittleBot, stop": it is paused). They are heard while LittleBot
    # plays something, so only with its own ears (audio.ears: auto).
    stop_commands: bool = True
    # --- while a video plays ---
    # The phrase pauses the video (position kept), the face comes back and live voice starts; see
    # docs/YOUTUBE_ON_PI.md section 10 for the measurements behind these defaults.
    during_videos: bool = True  # False: not listening while a video plays
    # Only these count while a video (or anything else) plays ([] = all of ``phrases``): "hey bot" is what videos say
    # by mistake most ("hey, but...", "hey buddy"); measured: about 4x fewer false triggers.
    video_phrases: list[str] = Field(default_factory=lambda: ["hey little bot", "hey lil bot",
                                                               "okay little bot", "okay lil bot"])
    # Stricter than min_confidence, because the video's sound reaches the microphone too; not used with LittleBot's
    # own ears (audio.ears: auto), which take it out.
    video_min_confidence: float = Field(default=0.7, ge=0.0, le=1.0)
    # Turn the video down after a "hey ..." so the rest of the phrase is heard over loud videos. Off by
    # default: videos say "hey" often, and every one dips the sound for video_duck_seconds.
    video_duck: bool = False
    video_duck_volume: float = Field(default=0.3, ge=0.0, le=1.0)  # of the video's volume
    video_duck_seconds: float = Field(default=2.0, gt=0.0, le=10.0)
    # The earcon plays once the video confirmed it paused (so it's heard over a quiet speaker), at most this late.
    video_pause_wait_seconds: float = Field(default=1.0, ge=0.0, le=5.0)
    # A call that paused a video, and nobody says anything this long after it connected: most likely the
    # wake word heard the video itself, so the call ends and the video carries on (0 = wait for the call's
    # own idle hang-up).
    video_no_words_seconds: float = Field(default=15.0, ge=0.0)
    # --- LittleBot's own trained "Hey LittleBot" model (littlebot/audio/oww.py, docs/WAKE_TRAINING.md) ---
    # A second check next to Vosk. off: not loaded. shadow: it scores the same microphone sound and logs its score
    # for every Vosk wake (and its own peaks) in data/wake/shadow.jsonl, changing nothing about waking. confirm:
    # Vosk only wakes LittleBot when the model's best score in the last oww_window_seconds is at least
    # oww_threshold. rescue: as shadow, and when Vosk heard a wake phrase but wasn't sure of it ("hey bot" at 0.55,
    # "... bot" not first), a model score of at least oww_rescue_threshold in the last oww_rescue_seconds wakes it
    # (7 first tries missed on the robot, 2026-11-02, had both). primary: the model's own score of at least
    # oww_primary_threshold wakes it, with Vosk (min_confidence) as the backup (the owner's choice, 2026-11-02).
    # Anything wrong with it (files, onnxruntime) switches it off with one warning: then Vosk alone, as before.
    oww_mode: Literal["off", "shadow", "confirm", "rescue", "primary"] = "off"
    oww_primary_threshold: float = Field(default=0.45, ge=0.05, le=1.0)
    # primary: the model's score wakes LittleBot only with a second opinion: Vosk heard a word of a wake phrase
    # ("little", "lil", "bot", even unsure) in the same few seconds, or someone's face is in front of the camera.
    # Alone it woke LittleBot ~50 times in a day on a cricket game, the TV and the room's noise, with nobody
    # speaking after (the robot, 2026-11-03). false: the model alone wakes it, as before.
    oww_primary_agree: bool = True
    oww_rescue_threshold: float = Field(default=0.7, ge=0.0, le=1.0)
    oww_rescue_seconds: float = Field(default=5.0, gt=0.0, le=9.0)  # a Vosk result comes after their sentence
    oww_threshold: float = Field(default=0.5, ge=0.0, le=1.0)  # confirm: Vosk's wake counts at this score or more
    oww_peak_threshold: float = Field(default=0.5, ge=0.0, le=1.0)  # a score this high with no Vosk wake is logged
    oww_window_seconds: float = Field(default=2.0, gt=0.0, le=5.0)  # the sound before Vosk's wake that is looked at
    oww_confirm_wait_seconds: float = Field(default=0.3, ge=0.0, le=1.0)  # confirm: wait this long for the model
    oww_model_dir: str = "wake"  # in the data folder (data/wake): hey_little_bot.onnx and the two feature models


class AIConfig(_Section):
    """The family's AI choices shared by the voices (the assistant, GPT-Live) and the cloud speech voice. The old
    push-to-talk voice's own keys (``RETIRED_AI_KEYS``) are ignored with a log note when a config still sets them."""

    # The longest answer for a child (the assistant's prompt; safety/policy.py max_reply_words).
    max_words: int = 60
    min_age_months_for_cloud: int = 0  # below this the cloud brain and cloud voice stay off (0: any age)
    # Who made LittleBot, told to the AI so it knows (littlebot/brain/identity.py); None: not said.
    creator: str | None = Field(default=None, max_length=40)
    creator_relation: str | None = Field(default=None, max_length=60)  # e.g. "the little one's dad"
    # The child's nickname (Settings -> profile) is told to the AI so it can use it; the parent can switch it off.
    share_child_name: bool = True
    # Safety-rule groups (littlebot/safety/content.py BLOCK_RULES) switched off for AI replies: the parent's
    # choice, [] = every rule on. The rules only stop what could harm a small child (e.g. "personal_info").
    relaxed_rules: list[str] = Field(default_factory=list)


class ChatGPTConfig(_Section):
    """Sign in with ChatGPT: the parent's own ChatGPT plan, no API key (see docs/CHATGPT.md).

    Uses OpenAI's Codex sign-in and the undocumented Codex endpoints (as the Codex CLI and
    WatchGPT do). They are not a public API and may change or stop working without notice.
    """
    originator: str = "littlebot"  # how requests identify themselves to OpenAI
    token_file: str = "chatgpt_auth.json"  # under data_dir, mode 0600; never sent to the browser
    # Text model for typed / push-to-talk replies and live-voice look-ups: the first one that works.
    models: list[str] = Field(default_factory=lambda: ["gpt-6-luna", "gpt-6-sol", "gpt-5.6-luna"])
    reasoning_effort: Literal["minimal", "low", "medium", "high"] = "low"
    # Camera looks ("how many fingers?", littlebot/chatgpt/look.py): models tried first for them (a faster
    # one, say; then chatgpt.models), the reasoning effort for simple questions and for counting / reading
    # (None: "none" / "minimal"), and the photo detail ("auto": low for simple questions, high for counting
    # and reading; "low" is fastest). The look's timing log line shows what each one costs.
    look_models: list[str] = Field(default_factory=list)
    # Hand-offs (the live voice asking the text model): models tried first for them (a smaller, faster one, say;
    # then chatgpt.models). [] = chatgpt.models, as before. scripts/chatgpt_models.py lists what the sign-in offers.
    handoff_models: list[str] = Field(default_factory=list)
    look_effort: Literal["none", "minimal", "low", "medium", "high"] | None = None
    look_count_effort: Literal["none", "minimal", "low", "medium", "high"] | None = None
    look_detail: Literal["auto", "low", "high"] = "auto"
    # --- live voice (GPT-Live speech-to-speech over WebRTC; needs the "live" extra: aiortc) ---
    live_model: str = "gpt-live-1-codex"
    # The voice to ask for first; if OpenAI refuses it, each of live_voice_fallbacks in turn.
    # Known GPT-Live voices: cove | arbor | breeze | ember | juniper | maple | sol | spruce | vale.
    live_voice: str = "bubbie"
    live_voice_fallbacks: list[str] = Field(default_factory=lambda: ["sol"])
    live_session_minutes: float = 10.0  # hard limit per conversation
    live_idle_hangup_seconds: float = 90.0  # hang up after this long with nobody talking
    live_connect_timeout_seconds: float = 20.0
    # The next settings, live_half_duplex to live_barge_in_*, are how a conversation works without LittleBot's own
    # ears (audio.ears); with them only live_barge_in: off, live_barge_in_max_pitch_hz, live_barge_in_false_alarm_ms
    # and live_half_duplex: false still mean something.
    # Don't send the microphone while LittleBot's voice plays (and for live_echo_tail_ms after), or the model
    # hears itself. With echo cancelling a grown-up can still talk over it (live_barge_in, below).
    live_half_duplex: bool = True
    live_echo_tail_ms: int = 450
    live_voice_level: float = 0.012  # RMS (0..1) above which the model's audio counts as speaking
    # Barge-in (littlebot/chatgpt/live_audio.py, BargeInDetector): a grown-up talking over the voice stops it and
    # is heard. auto = only with echo cancelling (PipeWire's echo-cancelled devices in use), on = always (with a
    # headset or hardware echo cancelling), off = never (half-duplex as before).
    live_barge_in: Literal["auto", "on", "off"] = "auto"
    live_barge_in_speech_ms: int = Field(default=300, ge=150, le=2000)  # voiced grown-up speech needed
    live_barge_in_over_echo_db: float = Field(default=8.0, ge=0.0, le=40.0)  # this much louder than the echo left
    live_barge_in_min_level: float = Field(default=0.008, ge=0.0, le=0.5)  # and at least this loud (RMS 0..1)
    live_barge_in_max_pitch_hz: float = Field(default=260.0, ge=150.0, le=400.0)  # higher voices: a child's
    live_barge_in_false_alarm_ms: int = Field(default=2500, ge=300, le=5000)  # no words from ChatGPT by then: carry on
    # "stop", "wait", "hold on" ... said over the voice stop it however short (littlebot/chatgpt/stop_words.py;
    # offline, with the wake word's Vosk model). Only with barge-in.
    live_stop_words: bool = True
    live_volume: float | None = None  # None = the speaker volume setting (always capped at max_volume)
    # A soft two-note sound while a hand-off is being worked on and the voice is quiet (after 1.5 s, then every
    # 3 s, at most 4 times), like smart speakers' "thinking" sound.
    live_thinking_sound: bool = True
    # --- asking LittleBot to do things (function calling, littlebot/chatgpt/tools.py) ---
    # Typed / push-to-talk chat and live-voice hand-offs may control the robot: volume, faces,
    # videos (YouTube search), activities, games, sleep, status ("how hot are you?").
    tools_enabled: bool = True
    max_tool_rounds: int = 6  # tool calls per answer ("play baby shark" = search + play)
    # OpenAI's own web search (the hosted "web_search" tool, as the Codex CLI sends it) for news, scores,
    # opening hours and other facts that change. Offered with the tools; if the endpoint refuses it,
    # LittleBot asks again without it and doesn't offer it again until restarted.
    web_search: bool = True


class TextConfig(_Section):
    """Which text model does LittleBot's text work during a voice chat: the screen director and its cards, the
    hand-offs (with their tool calls) and the browser's search words (docs/CLAUDE.md). The live voice itself is
    always GPT-Live, and camera looks always ChatGPT. The decider has its own choice (``decide.provider``)."""

    provider: Literal["chatgpt", "claude"] = "chatgpt"
    # claude: when Claude fails, times out or isn't set up, the same request goes to ChatGPT (LittleBot never goes
    # silent). Off: Claude's failure is the answer's failure (only for measuring Claude on its own).
    fallback: bool = True


class ClaudeConfig(_Section):
    """Claude on the Anthropic API (your ANTHROPIC_API_KEY: .env or data/anthropic_api_key, mode 0600), for
    ``text.provider: claude`` and ``decide.provider: claude`` (littlebot/brain/providers/claude.py, docs/CLAUDE.md).
    Needs the "claude" extra (pip install -e '.[claude]')."""

    model: str | None = None  # e.g. claude-haiku-5-5; set it in config/local.yaml. None: Claude isn't used
    # Tried in turn when ``model`` fails or is slow to say its first word, before ChatGPT (text.fallback), e.g.
    # [claude-haiku-4-5]. Each gets the same request, effort, thinking and first-word limit.
    fallback_models: list[str] = Field(default_factory=list)
    effort: Literal["low", "medium", "high"] = "low"
    # adaptive: the model thinks when it helps (counted in the tokens); disabled: never (fastest; Haiku 5.5 only,
    # at effort low..high). Requests LittleBot marks as simple ("minimal" effort) always go without thinking.
    thinking: Literal["adaptive", "disabled"] = "adaptive"
    max_tokens: int = Field(default=2048, ge=256, le=16000)  # room for thinking + a card's fields; replies are cut later
    # No first word from Claude by then: ChatGPT is asked instead (text.fallback). The caller's own timeout (15 s for
    # a hand-off) still bounds the whole answer.
    first_token_timeout_seconds: float = Field(default=4.0, ge=0.5, le=30.0)
    # Anthropic's web search (a server tool, billed per search on top of the tokens) for hand-offs about current
    # facts, as ChatGPT's web search is used now. Off: those questions are answered without a search.
    web_search: bool = True
    web_search_max_uses: int = Field(default=2, ge=1, le=5)
    base_url: str = "https://api.anthropic.com"
    key_file: str = "anthropic_api_key"  # under data_dir; read only when no other user can read it (chmod 600)


# Services LittleBot no longer listens or speaks with (2026-12-11). A config file or a kept dashboard choice that
# names one still loads: the name is dropped, and the new services take its place behind the ones that stay.
RETIRED_STT = ("deepgram", "cartesia", "openai")
RETIRED_TTS = ("openai", "local")  # the robot's own voice is always the last resort, without being listed


def _without(v: Any, retired: tuple[str, ...], now: list[str]) -> Any:
    if not isinstance(v, (list, tuple)) or not any(n in retired for n in v):
        return v
    kept = [n for n in dict.fromkeys(v) if n not in retired]
    order = kept + [n for n in now if n not in kept]
    return [n for n in order if n != "vosk"] + [n for n in order if n == "vosk"]  # the robot's own listens last


class AssistantConfig(_Section):
    """The fast voice pipeline (littlebot/assistant, docs/ASSISTANT.md): streaming speech-to-text with end-of-turn
    detection -> one brain call that talks, uses tools, sets the face and puts cards up -> streaming text-to-speech,
    with barge-in and a follow-up window. GPT-Live stays as the fallback (``pipeline: auto``)."""

    # auto: the assistant when a streaming STT key (Deepgram) and a fast TTS key (Cartesia or ElevenLabs) are set,
    # else GPT-Live as before; cascade: always the assistant (with what is there: OpenAI or local speech); live:
    # always GPT-Live.
    pipeline: Literal["auto", "cascade", "live"] = "auto"
    # Speech-to-text, first that works: deepgram (streaming, end-of-turn built in), cartesia (Ink 2, the same kind;
    # not a default), assemblyai (Universal-3.6 Pro, the same kind; not a default), openai (after LittleBot's own
    # end-of-turn), vosk (on the robot, offline).
    # (2026-12-11, the owner: AssemblyAI 3.7 first, ElevenLabs Scribe v3 Live behind it; Deepgram, Cartesia Ink and
    # OpenAI are out. A config file or a dashboard choice that still names one of them has it dropped, see
    # _retired. Vosk stays: it is what listens with the internet down.)
    stt: list[Literal["assemblyai", "elevenlabs", "vosk"]] = Field(
        default_factory=lambda: ["assemblyai", "elevenlabs", "vosk"])
    # Other streaming services fed the same sound in every chat, to compare: what each heard is logged side by side
    # (needs log_words; scripts/stt_compare.py lists the differences) and they change nothing. One name, a list
    # ([cartesia, assemblyai]), or "" = off.
    stt_shadow: list[Literal["assemblyai", "elevenlabs"]] = Field(default_factory=lambda: ["elevenlabs"])
    cartesia_stt_model: str = "ink-2"
    assemblyai_stt_model: str = "assemblyai-stt-3-7-realtime-agent"
    # Voice Focus: AssemblyAI keeps the voice at the microphone and turns down the TV and far-off voices before
    # making words. near-field (the stronger; AssemblyAI describes it for a microphone close to the mouth) |
    # far-field (described for a microphone across a room, like LittleBot's) | "" = off. The threshold, 0 to 1
    # (its own default 0.5): higher filters more, and may drop a quiet talker.
    # far-field since 2026-12-11: LittleBot's microphone is across the room from whoever talks, which is what
    # AssemblyAI describes far-field for; near-field is for a headset and may drop a voice from a distance.
    assemblyai_voice_focus: Literal["", "near-field", "far-field"] = "far-field"
    assemblyai_voice_focus_threshold: float | None = Field(default=None, ge=0.0, le=1.0)
    # ElevenLabs Scribe (stt/scribe.py). The background filter is off by default there; on here for the TV.
    elevenlabs_stt_model: str = "scribe_v3_live"
    elevenlabs_stt_filter_background: bool = True
    # AssemblyAI ends a turn after this much quiet even when the words don't read as finished (Deepgram's 3000 ms
    # made three of twenty turns end 3-4 s late on the robot, 2026-11-02; its own 1280 still ended them ~1.5 s after
    # the voice stopped; 560 ended them ~0.8 s after, which cut some sentences off mid-way: this ends them ~1 s after,
    # and more words before the answer starts still join the turn)
    assemblyai_max_turn_silence_ms: int = Field(default=750, ge=200, le=10000)
    # Its first words come this long after speech starts (its default 500): 0 confirms a barge-in soonest; raise it
    # if fillers or noise stop LittleBot too often
    assemblyai_interruption_delay_ms: int = Field(default=0, ge=0, le=2000)
    assemblyai_continuous_partials: bool = True  # words every second or so while they talk on without a pause
    deepgram_model: str = "flux-general-en"
    # Flux: how sure the turn ended. On the robot (2026-10-31, 18 phrases in OpenAI voices streamed at real time):
    # 0.6 ended turns 0.1-0.25 s sooner than 0.7 (up to 0.6 s on "and divide that by four."), every phrase whole;
    # 0.55 cut "Hey little bot. Add milk and eggs to my shopping list." after "Hey little bot."
    deepgram_eot_threshold: float = Field(default=0.6, ge=0.5, le=0.9)
    deepgram_eot_timeout_ms: int = Field(default=3000, ge=500, le=10000)  # Flux: a turn ends after this much quiet
    # Words Flux listens harder for (its keyterm prompting), with the robot's own name added: "A little louder,
    # please." came as "A little leopard, please." and started a leopard video (the robot, 2026-10-31).
    deepgram_keyterms: list[str] = Field(default_factory=lambda: ["louder", "quieter", "volume"])
    # Also the family's names, Spotify playlists and artists, smart-home devices and names from the last few turns,
    # fresh for each chat and after every turn (littlebot/assistant/keyterms.py). False: only the words above.
    personal_keyterms: bool = True
    # Flux's "probably done" signal: the brain starts then, and its first sentence is made into voice (heard, and its
    # tools run, only once the turn really ended; if they go on talking it is dropped). On the robot's clips
    # (2026-10-31): 0.3 came a median 0.01 s after their speech ended (0.4: 0.16 s), the turn's end 0.29 s after it,
    # so the answer is nearly ready when the turn ends; it also fires after "Hey little bot." (dropped). None: off.
    deepgram_eager_eot_threshold: float | None = Field(default=0.3, ge=0.3, le=0.9)
    openai_stt_model: str = "gpt-4o-mini-transcribe"
    language: str = "en"
    # Text-to-speech, first that works: cartesia (fastest first audio), elevenlabs, openai, local (piper / espeak).
    # (2026-12-11, the owner: Sonic 3.6 first, ElevenLabs v4 Turbo, Fish Audio and Qwen behind it to compare; the
    # older backups, OpenAI's voice and the robot's own, are out of the order. The robot's own voice is still the
    # last resort when no service answers: without it LittleBot would say nothing with the internet down.)
    tts: list[Literal["cartesia", "elevenlabs", "fish", "qwen"]] = Field(
        default_factory=lambda: ["cartesia", "elevenlabs", "fish", "qwen"])
    cartesia_model: str = "sonic-3.6"
    # "Tessa": an emotive voice Cartesia recommends for companions (soft, warm; follows the emotion below). The
    # earlier default, "Katie" (f786b574-daa5-4673-aa0c-cbe3e8534c02), sounded too forceful on the robot.
    cartesia_voice: str = "6ccbfb76-1fc6-48f7-b71d-91ac6298247b"
    # 0.6-1.5 (1.0 normal), or slowest | slow | normal | fast | fastest. Normal: Tessa is unhurried as she is
    # (0.92 was tried on the robot, 2026-10-31, and put back).
    cartesia_speed: float | Literal["slowest", "slow", "normal", "fast", "fastest"] = 1.0
    # The voice's emotion when a sentence has no mood of its own (calm, content, ... from Cartesia's list; null:
    # read from the words). Sentences the brain tags [happy], [sad] ... get a matching gentle one.
    cartesia_emotion: str | None = "calm"
    # Words the voices say wrong, respelled for them (whole words, any case): on the robot Cartesia said "Genghis"
    # as "Genga" (2026-10-31). Add your own in config/local.yaml (e.g. a name: {"Siobhan": "Shivawn"}).
    # "Kilometers" came out as "kilomters", a syllable short (the owner, 2026-12-09): said as two words it is clear.
    pronunciations: dict[str, str] = Field(default_factory=lambda: {
        "Genghis": "Jenghis", "kilometers": "kilo meters", "kilometer": "kilo meter",
        "kilometres": "kilo meters", "kilometre": "kilo meter"})
    # Cartesia requests open at once (the free plan allows 2; one is left for a sentence just cut off, which
    # Cartesia still counts for a moment). Raise it on a paid plan only if sentences ever wait for each other.
    cartesia_concurrency: int = Field(default=1, ge=1, le=20)
    # Cartesia over its websocket (one kept-open connection; the HTTP stream if it fails): on the robot
    # (2026-11-03) its first sound came at about 200 ms against 335 ms over HTTP.
    cartesia_websocket: bool = True
    # Eleven v4 Turbo. ElevenLabs documents it for its "Text to Dialogue" websocket; LittleBot asks for it over the
    # plain streamed request and, if that is refused, uses elevenlabs_fallback_model for the rest of the run.
    elevenlabs_model: str = "eleven_v4_turbo"
    elevenlabs_fallback_model: str = "eleven_flash_v2_5"
    # Fish Audio (S3 Pro). fish_voice: a voice model's ID from fish.audio ("" = the service's own default voice).
    fish_model: str = "s3-pro"
    fish_voice: str = ""
    fish_latency: Literal["low", "normal", "balanced"] = "balanced"
    # Qwen TTS (Alibaba Cloud Model Studio, the international endpoint). Voices: Cherry, Serena, Ethan, Jennifer ...
    # qwen-audio-3.1-tts-plus needs qwen_workspace_id (Model Studio's workspace ID: it is part of the address);
    # its voices: longanhuan_v3.1, longanlingxin_v3.1, longanfengyue_v3.1, xunanchuan_v3.1. The English-named
    # voices (Emily_v3.1, Luna_v3.1 ...) belong to qwen-audio-3.1-tts-flash. tts/qwen.py.
    qwen_model: str = "qwen-audio-3.1-tts-plus"
    qwen_voice: str = "longanhuan_v3.1"
    qwen_workspace_id: str = ""
    elevenlabs_voice: str = "cgSgspJ2msm6clMCkdW9"  # "Jessica": warm, conversational
    openai_tts_model: str = "gpt-4o-mini-tts"
    openai_tts_voice: str = "coral"
    tts_first_audio_timeout_seconds: float = Field(default=2.5, ge=0.3, le=10.0)  # then the next TTS is asked
    # The brain: claude.model (Haiku 5.5) with claude.fallback_models then ChatGPT (littlebot/brain/text_model.py).
    max_reply_tokens: int = Field(default=400, ge=64, le=4000)
    # No first word (or tool) from the brain's first request by then: the next model is asked. On the robot
    # (2026-10-31) 115 answers began within 1.26 s (median 0.63 s) and one stalled: claude.first_token_timeout_seconds
    # (4 s, still for the rounds after a tool's result) left 5 s of silence.
    brain_first_word_seconds: float = Field(default=2.0, ge=0.5, le=30.0)
    reply_timeout_seconds: float = Field(default=20.0, ge=3.0, le=120.0)
    # think_harder: hard questions go to this model (adaptive thinking) while a short line plays. None: off.
    deep_model: str | None = "claude-sonnet-5-5"
    deep_timeout_seconds: float = Field(default=45.0, ge=5.0, le=180.0)
    # A brake on the cloud brain: at most this many requests a day (answers and backup cards; littlebot/assistant/
    # care.py), then a short "my internet brain is resting until tomorrow". 0 = no cap.
    max_requests_per_day: int = Field(default=1000, ge=0, le=100000)
    # Turn-taking without a streaming STT: quiet this long after speech ends the turn (shorter after a complete
    # sentence, longer after "and", "um" ...).
    end_of_turn_ms: int = Field(default=650, ge=200, le=3000)
    max_turn_seconds: float = Field(default=30.0, ge=3.0, le=120.0)
    # Who has the floor (littlebot/assistant/floor.py): the first voice of a round is the one answered as soon as
    # IT stops, even if others keep talking; others are ignored while LittleBot answers and only that voice can talk
    # over it; anyone may talk once the answer was said. Their voice: as loud as them, give or take floor_level_db
    # (people further away are quieter), at their pitch (and voiceprint, with voice recognition on).
    first_speaker: bool = True
    floor_level_db: float = Field(default=12.0, ge=3.0, le=30.0)
    # In a busy room their turn ends this long after THEIR voice stopped (longer after "and", "um"; x1.4 for a
    # child's voice: children pause more mid-sentence).
    busy_end_of_turn_ms: int = Field(default=800, ge=300, le=3000)
    # Each person's own memories (littlebot/assistant/people.py): after a chat with someone it recognised (anyone
    # on Who's who), one small model request picks out what is worth remembering about the people it knows, kept
    # on the robot (the Assistant page lists them). False: only what it is asked to remember.
    people_memories: bool = True
    # After an answer LittleBot keeps listening this long for a follow-up (no wake word needed), then the
    # session ends. 0: one question per wake word.
    follow_up_seconds: float = Field(default=8.0, ge=0.0, le=60.0)
    # after the wake word, wait this long for words (from when it starts to listen)
    first_words_seconds: float = Field(default=7.0, ge=2.0, le=30.0)
    session_minutes: float = Field(default=20.0, ge=1.0, le=240.0)
    history_turns: int = Field(default=12, ge=0, le=60)  # earlier exchanges sent with each question
    history_minutes: float = Field(default=15.0, ge=0.0, le=240.0)  # kept in memory (RAM only) between sessions
    barge_in: bool = True  # talk over LittleBot to interrupt it (needs echo cancelling, as GPT-Live's)
    # What interrupts an answer. "talk": a voice near the robot pauses it at once to listen, and their words stop
    # it (it resumes if there were none). "words": it talks on while it listens and stops once speech-to-text
    # has their words; on the robot speech-to-text heard nothing over the voice that way (2026-12-11), so it is
    # not the default. "stop_word": only "stop", "wait", "hold on" ... The stop words work in all three.
    interrupt: Literal["words", "stop_word", "talk"] = "talk"
    # Only a sound at least this loud at its loudest (RMS 0..1) can interrupt: a far-off voice or the TV in the
    # next room, quieter than this at the microphone, never pauses it. The owner talking to it from the same
    # room measured 0.17 to 0.45; raise it if far sounds still pause it, lower it if you have to speak up. 0: off.
    interrupt_near_level: float = Field(default=0.1, ge=0.0, le=0.9)
    # Whose voice can talk over LittleBot. starter: the one it is talking with (listen_to). anyone: whoever talks (their
    # words are still passed over unless listen_to is anyone too, and then it carries on where it stopped). family:
    # only the voices on Who's who (needs "Recognise family voices" switched on and a voice recording for each
    # person): when the voice pauses for someone, what they say in the next second or two is compared with the
    # family's voiceprints, and for anyone else it plays on and their words are passed over. Too little speech to tell
    # ("hm"), or in a game: as with anyone. The stop words still work for everyone.
    interrupt_voices: Literal["starter", "anyone", "family"] = "starter"
    # Whose words LittleBot listens to at all (assistant/one_to_one.py). starter: whoever said "Hey LittleBot", known or
    # not, until the conversation is over: with several people talking, one after the other or at once, only that voice
    # is heard and answered. Its own ears follow the voice from the wake phrase on; with "Recognise family voices"
    # on, voiceprints check them. Somebody else says "Hey LittleBot": now it is theirs. A game takes anyone's answer;
    # "stop" works for everyone. (The owner, 2026-12-23: with several people speaking it should only pick up the one
    # who started the conversation, and ask somebody completely new for their name.)
    # family: the same, but nobody else than the people on Who's who gets an answer at all (a guest, the TV). Needs
    # "Recognise family voices" and a voice recording per person, else it is as starter and says so in the log; too
    # little speech to tell is taken. (The default from 2026-12-13 to 2026-12-24.)
    # anyone: everybody's words, whoever started it (first_speaker still holds).
    listen_to: Literal["starter", "anyone", "family"] = "starter"
    # Somebody whose voice LittleBot has never heard before gets their answer, and is then asked for their name, to put
    # them on Who's who together with their voiceprint (assistant/meeting.py; only with "Recognise family voices" on,
    # never the little one, and not again if they'd rather not). false: it never asks.
    ask_names: bool = True
    # ... how alike (0..1) the voice must be to someone's voiceprint to count as family when it isn't sure who
    # (a sure match always counts). The log's "barge-in family voice" lines show the scores to set it from.
    interrupt_voice_score: float = Field(default=0.4, ge=0.1, le=0.9)
    # With a voice being answered, a very loud short sound ("STOP!") interrupts only at that voice's pitch (the fix
    # of 2026-12-11: LittleBot's own voice cut three answers at 254 to 417 Hz). false: at any grown-up's pitch.
    interrupt_raised_at_their_pitch: bool = True
    # A sound over the voice is compared with what the speaker has just played: at this match (0..1) or more it is
    # LittleBot's own voice and doesn't interrupt. 0: only measured (match=... in the log), nothing decided by it.
    # 0.5 since 2026-12-12, a second check behind the pitch one: on the robot the owner's five interruptions
    # matched 0.12 to 0.23; LittleBot's own voice measured 0.7 and up off the robot (not yet measured on it: every
    # sound's log line has match= now, to set this from).
    interrupt_own_match: float = Field(default=0.5, ge=0.0, le=1.0)
    # The voice's loud syllables are kept under this many times its usual loudness (1.5: evened out, a little
    # flatter), so less of it gets past the echo canceller. 0: as it comes.
    voice_peak_ratio: float = Field(default=0.0, ge=0.0, le=6.0)
    thinking_sound: bool = True  # a soft sound while a slow tool runs
    earcon: bool = True  # a short sound when the wake word is heard (skipped when they keep talking)
    expressions: bool = True  # the brain's [happy] / [curious] tags drive the face sentence by sentence
    # An answer with facts said without a card (the brain skips one on some how-to and number questions): a short
    # second request makes one from the answer while it is being said (no wait; a cheap Haiku call).
    card_backup: bool = True
    log_timings: bool = True  # one "assistant turn:" line per answer (stt, brain, first audio; never the words)
    # For testing only (off: what is said is never written anywhere): the words heard and said go in the log too.
    log_words: bool = False

    @field_validator("stt_shadow", mode="before")
    @classmethod
    def _one_or_more(cls, v: Any) -> Any:  # "assemblyai" = [assemblyai]; "" or none = off
        if v is None or v == "":
            return []
        if isinstance(v, str):
            v = [v]
        return [n for n in dict.fromkeys(v) if n not in RETIRED_STT] if isinstance(v, (list, tuple)) else v

    @field_validator("stt", mode="before")
    @classmethod
    def _retired_stt(cls, v: Any) -> Any:
        return _without(v, RETIRED_STT, ["assemblyai", "elevenlabs", "vosk"])

    @field_validator("tts", mode="before")
    @classmethod
    def _retired_tts(cls, v: Any) -> Any:
        return _without(v, RETIRED_TTS, ["cartesia", "elevenlabs", "fish", "qwen"])


class SkillsConfig(_Section):
    """LittleBot's skills (littlebot/skills): tools for both voices. Each one can be switched off here."""

    memory: bool = True  # remember / recall / forget facts about the family (SQLite, on the robot only)
    memory_prompt_facts: int = Field(default=40, ge=0, le=200)  # the most recent facts sent with every question
    reminders: bool = True  # reminders and alarms ("remind me at 6 to call mom", "wake me at 7")
    reminder_snooze_minutes: int = Field(default=9, ge=1, le=60)
    alarm_ring_seconds: int = Field(default=60, ge=5, le=600)
    lists: bool = True  # shopping, to-do and any named list
    messages: bool = True  # "tell Amara her lunch is in the fridge": given when she next talks to LittleBot
    baby_log: bool = True  # feeds, diapers, sleep and medicine by voice ("when did she last eat?")
    persona: str = "warm"  # warm | witty | calm | concise | playful (or changed by voice: "be more concise")
    briefing: bool = True  # "good morning": weather, reminders, lists, headlines
    news_feeds: list[str] = Field(default_factory=lambda: [  # RSS or Atom; a briefing takes their top stories in turns
        "https://www.cbc.ca/webfeed/rss/rss-topstories",
        "https://www.cbc.ca/webfeed/rss/rss-canada-hamiltonnews",  # home (Hamilton, Ontario)
        "https://feeds.bbci.co.uk/news/world/rss.xml",
    ])
    news_items: int = Field(default=5, ge=1, le=15)
    routines: bool = True  # "when I say good night, turn off the lights and set an alarm for 7"
    translator: bool = True
    translator_idle_minutes: float = Field(default=15.0, ge=1.0, le=240.0)  # interpreter mode ends after this long quiet
    music: bool = True  # "play some jazz": YouTube audio with a now-playing screen
    # Where "play some jazz" plays from (littlebot/skills/music.py): auto = Spotify when it is connected and the
    # robot's Spotify receiver is visible (docs/SPOTIFY.md), else YouTube; "play it on YouTube" always works.
    music_provider: Literal["auto", "spotify", "youtube"] = "auto"
    # Spotify (littlebot/skills/spotify.py; needs Spotify Premium): the Client ID of the owner's app on
    # developer.spotify.com (not a secret; the dashboard can set it too). The sign-in is kept in
    # data/spotify_token.json (chmod 600). Plays on the robot's own Spotify Connect receiver
    # (scripts/setup_spotify.sh), found by this name.
    spotify: bool = True
    spotify_client_id: str = ""
    spotify_device_name: str = "LittleBot"
    spotify_duck_percent: int = Field(default=20, ge=0, le=100)  # music volume while someone talks to LittleBot
    spotify_explicit: bool = False  # False: never pick a song marked explicit (set the account's own filter too)
    spotify_timeout_seconds: float = Field(default=6.0, gt=0, le=30)
    # Home Assistant (smart home): its address, e.g. http://homeassistant.local:8123; the long-lived access token
    # goes in .env (HOME_ASSISTANT_TOKEN) or data/home_assistant_token (chmod 600). Empty: no smart-home tools.
    home_assistant_url: str = ""
    home_timeout_seconds: float = Field(default=5.0, gt=0, le=30)
    # Calendar (littlebot/skills/agenda.py, docs/CALENDAR.md): Google Calendar (see, add, move and cancel events;
    # connected with scripts/setup_calendar.py) and/or calendars' secret iCal addresses (see only; CALENDAR_ICS_URL
    # in .env or data/calendar_ics_url, chmod 600, several separated by spaces). Neither set up: no calendar tools.
    calendar: bool = True
    calendar_default: str = ""  # the calendar new events go on, by name ("" = the main Google calendar)
    calendar_timeout_seconds: float = Field(default=6.0, gt=0, le=30)
    # Heads-ups (littlebot/skills/heads_up.py): LittleBot speaks up by itself when something is coming, and sends it
    # to the family's phones too once scripts/setup_phone.py has set up ntfy (NTFY_TOPIC / data/ntfy_topic). The
    # parent can change these by voice ("stop telling me about the weather"); the defaults are here.
    heads_up: bool = True
    heads_up_calendar_minutes: int = Field(default=30, ge=0, le=240)  # before an event with a time (0: none)
    heads_up_weather: bool = True  # rain, snow or storms expected within a few hours
    heads_up_quiet_hours: str = "21:30-07:00"  # nothing said out loud then (the phone still gets it); "" = never
    ntfy_server: str = "https://ntfy.sh"  # or your own ntfy server
    # "Find my phone" (littlebot/skills/find_phone.py, docs/FIND_PHONE.md): Apple's Find My rings an iPhone for real
    # once scripts/setup_find_my.py signed in; any phone with the ntfy app gets a loud alert, sent again every few
    # seconds for find_phone_ring_seconds.
    find_phone: bool = True
    find_phone_ring_seconds: int = Field(default=30, ge=0, le=180)
    # Doorbell and camera alerts (littlebot/skills/doorbell.py, docs/DOORBELL.md): a secret web address a phone or
    # Home Assistant calls when the doorbell rings or a camera sees someone; LittleBot says it. Off: no address, no
    # tools. What is said changes by voice ("stop telling me about motion") or on the dashboard.
    doorbell: bool = True


class VoiceGamesConfig(_Section):
    """Voice + screen games for grown-ups and the family (littlebot/games/voice): trivia, hangman, 20 questions,
    riddles, would you rather, and the party games for named players (categories, two truths and a lie, higher or
    lower, closest wins). Scores are kept on the robot."""

    enabled: bool = True
    trivia_questions: int = Field(default=10, ge=3, le=30)  # per round, for one person
    party_rounds: int = Field(default=3, ge=1, le=10)  # with named players: rounds (everyone has a turn each)
    voice_games_ask_players: bool = True  # trivia and the other group games ask "How many players?" first
    trivia_steals: bool = True  # with players: a missed question goes to the next player for a steal
    use_model_questions: bool = True  # fresh trivia from the text model; off (or no model): the built-in bank
    hangman_words: int = Field(default=5, ge=1, le=20)  # per round
    riddles_per_round: int = Field(default=5, ge=1, le=20)
    would_you_rather_per_round: int = Field(default=5, ge=1, le=20)
    sounds: bool = True  # a chime for right / wrong answers when the skill speaks for itself (tools, card taps)


class InfoConfig(_Section):
    """Live information for the tools: the weather (Open-Meteo, no key) and the time (littlebot/info).

    The parent's choice on the dashboard (Settings, "Weather & time") wins over ``location`` / ``units``."""

    # Home, for the weather: a place ("Toronto", "Springfield, Illinois") or "lat, lon". "" = approximate,
    # from the robot's internet connection (``locate_by_ip``).
    location: str = ""
    units: Literal["auto", "celsius", "fahrenheit"] = "auto"  # auto: from home's country, else the locale
    locate_by_ip: bool = True  # no home place set: ask a free service where the robot's public IP is (cached)
    timezone: str = ""  # IANA name ("America/Toronto") for the time tool; "" = the robot's own time zone
    timeout_seconds: float = Field(default=3.0, gt=0, le=30)  # per answer, all requests together
    cache_minutes: float = Field(default=10.0, ge=0)  # a forecast is reused this long


class TrafficConfig(_Section):
    """Live traffic for the tools: how long a drive takes right now (littlebot/info/traffic.py, docs/TRAFFIC.md).

    The key of each traffic service goes in .env (GOOGLE_MAPS_API_KEY, TOMTOM_API_KEY), on the dashboard's Keys page
    or in a key file under data/ (chmod 600), never here. Saved places (home, work ...) are the parent's, set on the
    dashboard (Settings, "Traffic"): they are kept in the robot's database, not in a config file."""

    enabled: bool = True
    # Asked in this order; the first one that has a key answers. The next is asked only when that one refuses its
    # key, is over its limit or can't be reached. google: Google Maps Platform's Routes API; tomtom: TomTom's
    # Routing and Search APIs.
    providers: list[Literal["google", "tomtom"]] = Field(default_factory=lambda: ["google", "tomtom"])
    # No key at all (or every key refused): Google Maps' directions for the two places open in the browser view on
    # LittleBot's screen instead (littlebot/browser), and LittleBot says the map is there.
    map_fallback: bool = True
    timeout_seconds: float = Field(default=6.0, gt=0, le=30)  # per answer, all requests together
    cache_minutes: float = Field(default=2.0, ge=0, le=30)  # the same drive asked again this soon: the same answer

    @field_validator("providers", mode="before")
    @classmethod
    def _one_or_more(cls, v: Any) -> Any:
        if isinstance(v, str):
            return [v]
        return list(dict.fromkeys(v)) if isinstance(v, (list, tuple)) else v


class ScreensConfig(_Section):
    """Info cards on the face screen during voice chats (littlebot/screens, docs/SCREENS.md).

    The parent's switches (dashboard Privacy page: ``screens.enabled``, ``screens.web_pictures``) can
    turn them off; ``enabled: false`` here switches the feature off whatever the parent chose."""

    enabled: bool = True
    # After the voice chat ends a card stays this long (a running timer stays until it is done).
    linger_seconds: float = Field(default=30.0, ge=0.0, le=600.0)
    presenter_backing: bool = True  # the presenter's eyes sit on a little patch of LittleBot's pink face


DecideFeature = Literal["cards", "routing", "answered", "browser", "naming", "videos", "names", "concern",
                        "addressed"]
DecideMode = Literal["off", "shadow", "on"]


class DecideConfig(_Section):
    """Fast decision models for LittleBot's small multiple-choice calls (littlebot/decide, docs/DECISIONS.md).

    ``provider``: off (nothing is sent), jev (TypeSafe's Jev, TYPESAFE_API_KEY), openai (OpenAI's Decisions
    API, OPENAI_API_KEY) or claude (Claude answering the same questions, ANTHROPIC_API_KEY; ``claude_model``). Each feature is off, shadow (it decides alongside LittleBot's own way and only logs
    both) or on (its answer is used when it is sure enough, else LittleBot's own way)."""

    provider: Literal["off", "jev", "openai", "claude"] = "off"
    jev_model: str = "jev-latest"
    claude_model: str | None = None  # None: claude.model (set in config/local.yaml)
    jev_base_url: str = "https://api.typesafe.ai"
    openai_model: str = "gpt-6-luna"
    openai_base_url: str = "https://api.openai.com/v1"
    timeout_seconds: float = Field(default=2.0, ge=0.3, le=10.0)
    # Feature -> mode; a feature not listed uses default_mode.
    default_mode: DecideMode = "shadow"
    modes: dict[DecideFeature, DecideMode] = Field(default_factory=dict)
    min_confidence: float = Field(default=0.5, ge=0.0, le=1.0)  # a choice below this: LittleBot's own way
    yes_at: float = Field(default=0.7, ge=0.5, le=1.0)  # a yes/no answer counts as yes from here (no below 1 - this)
    max_requests_per_hour: int = Field(default=600, ge=1)
    max_requests_per_day: int = Field(default=4000, ge=1)
    failures_to_pause: int = Field(default=5, ge=1)  # this many failures in a row: no requests for pause_seconds
    pause_seconds: float = Field(default=120.0, ge=5.0)
    # Each logged decision also says what the decider was shown (what was heard and said) and who face / voice
    # recognition saw, so a parent can judge who was right. Only while a provider is chosen.
    log_context: bool = True

    @field_validator("provider", "default_mode", mode="before")
    @classmethod
    def _yaml_switch(cls, v: Any) -> Any:  # YAML reads a bare on / off as true / false
        return ("on" if v else "off") if isinstance(v, bool) else v

    @field_validator("modes", mode="before")
    @classmethod
    def _yaml_switches(cls, v: Any) -> Any:
        if isinstance(v, dict):
            return {k: ("on" if m else "off") if isinstance(m, bool) else m for k, m in v.items()}
        return v


class BrowserConfig(_Section):
    """The browser view: Google (SafeSearch on) on LittleBot's screen when a grown-up asks for it
    (littlebot/browser, docs/BROWSER.md). Uses the same Chromium as the videos (``media.browser_command``).

    The parent's switch (dashboard Privacy page: ``browser.enabled``) can turn it off; ``enabled: false`` here
    switches the feature off whatever the parent chose."""

    enabled: bool = True
    # After the voice chat ends the browser stays this long with nobody touching the page (like a card's linger:
    # Chromium is the biggest thing on the Pi).
    idle_seconds: float = Field(default=30.0, ge=10.0, le=1800.0)
    # During the chat: closes this long after they talked about something else (no browser words, no touch).
    moved_on_seconds: float = Field(default=20.0, ge=5.0, le=600.0)
    zoom: float = Field(default=1.25, ge=0.75, le=2.5)  # pages are this much bigger (1024x600 screen: 819x480 px)
    # Claim to be an Android phone so sites send their phone layout. Off: LittleBot says what it is (Chromium on
    # Linux); Google asks fewer "are you a robot?" questions of a browser that doesn't pretend.
    mobile_layout: bool = False
    kiosk: bool | None = None  # full screen; None = on the robot (Raspberry Pi) only, a 1024x600 window elsewhere
    start_timeout_seconds: float = Field(default=20.0, ge=2.0, le=120.0)  # Chromium's DevTools must answer by then
    read_chars: int = Field(default=3000, ge=200, le=10000)  # page text handed to the voice ("what does it say?")
    extra_args: list[str] = Field(default_factory=list)  # more Chromium switches (e.g. --renderer-process-limit=2)


class MirrorConfig(_Section):
    """Phone screen mirroring on LittleBot's screen (littlebot/mirror, docs/MIRRORING.md): an iPhone through AirPlay
    (UxPlay) or an Android phone through scrcpy over Wi-Fi (adb wireless debugging), only while someone asked for it.

    The parent's switch (dashboard Assistant page: ``mirror.enabled``) can turn it off; ``enabled: false`` here
    switches the feature off whatever the parent chose. A program that isn't installed makes that phone kind
    "not installed" (scripts/setup_mirroring.sh says what to install)."""

    enabled: bool = True
    uxplay_command: str = "uxplay"  # a name on PATH or an absolute path
    scrcpy_command: str = "scrcpy"
    adb_command: str = "adb"
    airplay_name: str = Field(default="LittleBot", min_length=1, max_length=40)  # what the iPhone's list shows
    # The AirPlay receiver waits this long for an iPhone to start mirroring, then stops again (it isn't left open on
    # the Wi-Fi). Android: scrcpy starts at once, or not at all.
    wait_seconds: float = Field(default=90.0, ge=15.0, le=600.0)
    # The longer side of the phone's picture in pixels; 0 = the screen's longer side (display.width / height).
    max_size: int = Field(default=0, ge=0, le=1920)
    fps: int = Field(default=30, ge=5, le=60)
    android_bit_rate_mbps: float = Field(default=4.0, ge=0.5, le=20.0)  # scrcpy's --video-bit-rate
    # The phone's sound out of LittleBot's speaker (beside the voice, never through its speaker lease). Off: the
    # wake word and "stop" hear the room, not the phone.
    sound: bool = False
    # Android only: taps on LittleBot's touch screen work the phone. Off: only the phone itself controls it
    # (a child tapping the robot's screen can't use a grown-up's phone).
    touch_control: bool = False
    video_sink: str = "waylandsink"  # UxPlay's GStreamer video sink (-vs): waylandsink | autovideosink | kmssink ...
    extra_uxplay_args: list[str] = Field(default_factory=list)
    extra_scrcpy_args: list[str] = Field(default_factory=list)


class NanitConfig(_Section):
    """The Nanit baby camera on LittleBot's screen (littlebot/nanit, docs/NANIT.md), when a grown-up asks.

    An unofficial community bridge (indiefan/home_assistant_nanit, built and signed in by scripts/setup_nanit.sh,
    run by the systemd user unit ``littlebot-nanit.service``) asks the camera to send its picture to the robot;
    ffplay shows it full screen. Not set up: the voice and the dashboard say how. The parent's switch
    (``nanit.enabled``, dashboard Assistant page) can turn it off; ``enabled: false`` here switches it off whatever
    the parent chose."""

    enabled: bool = True
    ffplay_command: str = "ffplay"  # a name on PATH or an absolute path
    bridge_command: str = "~/.local/nanit-bridge/bin/nanit"  # what setup_nanit.sh builds ("set up?")
    systemctl_command: str = "systemctl"
    unit: str = Field(default="littlebot-nanit.service", pattern=r"^[A-Za-z0-9@_.-]+\.service$")
    rtmp_port: int = Field(default=1935, ge=1, le=65535)  # the bridge's RTMP server (setup_nanit.sh's port)
    # The baby's sounds through the system's sound (beside the voice, never through its speaker lease). The
    # parent's switch (``nanit.sound``) starts from this.
    sound: bool = True
    # The camera view closes by itself after this many minutes, so it doesn't run all night by accident; 0 = never.
    max_minutes: int = Field(default=30, ge=0, le=720)
    # The picture must start by then, else the view closes and says why (the bridge or the camera).
    start_timeout_seconds: float = Field(default=20.0, ge=5.0, le=120.0)
    extra_ffplay_args: list[str] = Field(default_factory=list)


class HomeCamsConfig(_Section):
    """Home cameras on LittleBot's screen (littlebot/homecams, docs/HOME_CAMERAS.md), when someone asks.

    Cameras that stream on the home network by themselves (RTSP: the garage's Eufy Outdoor Cam Pro). They are listed,
    with their stream passwords, in ``data/cameras.json`` (chmod 600), which scripts/setup_camera.py writes. The
    parent's switch (``homecams.enabled``, dashboard) can turn them off; ``enabled: false`` here switches them off
    whatever the parent chose."""

    enabled: bool = True
    ffplay_command: str = "ffplay"  # a name on PATH or an absolute path
    # The camera's sound through the system's sound. The parent's switch (``homecams.sound``) starts from this.
    sound: bool = False
    # The view closes by itself after this many minutes, so it doesn't run all night by accident; 0 = never.
    max_minutes: int = Field(default=10, ge=0, le=720)
    # The picture must start by then, else the view closes and says why (the camera can't be reached, or no picture).
    start_timeout_seconds: float = Field(default=15.0, ge=5.0, le=120.0)
    extra_ffplay_args: list[str] = Field(default_factory=list)


class CaptureConfig(_Section):
    """Photos and videos by voice ("Hey LittleBot, take a picture" / "record this" / "stop recording"), the gallery on
    the screen and the dashboard, and sharing to a phone (littlebot/capture, docs/PHOTOS.md).

    Everything stays on the robot (``data/<folder>``): nothing is uploaded. Sharing makes a link to one photo or video
    on the robot itself (the phone opens it over the home Wi-Fi); only that link goes through the phone notification.
    The parent's switches (dashboard Photos page: ``capture.enabled``, ``capture.video_sound``) start from these;
    ``enabled: false`` here switches the feature off whatever the parent chose."""

    enabled: bool = True
    folder: str = Field(default="gallery", min_length=1, max_length=80)  # under data_dir
    photo_width: int = Field(default=1920, ge=320, le=4096)  # never upscaled: the camera's picture at most
    photo_quality: int = Field(default=92, ge=40, le=98)
    countdown_seconds: int = Field(default=3, ge=0, le=10)  # "3, 2, 1" before a voice photo (0 = at once)
    show_seconds: float = Field(default=8.0, ge=0.0, le=120.0)  # a new photo shows on the screen this long
    video_width: int = Field(default=1280, ge=320, le=1920)  # 1280x720: ~1 core of the Pi 5 at 30 fps
    video_fps: int = Field(default=30, ge=5, le=30)
    video_crf: int = Field(default=23, ge=16, le=35)  # H.264 quality (lower = better and bigger)
    video_preset: Literal["ultrafast", "superfast", "veryfast", "faster", "fast", "medium"] = "veryfast"
    video_sound: bool = True  # the room's sound in videos (the microphone privacy switch still wins)
    audio_source: str = Field(default="default", min_length=1, max_length=200)  # PipeWire/Pulse source for ffmpeg
    max_video_minutes: float = Field(default=10.0, ge=0.5, le=60.0)  # a recording stops by itself after this
    min_free_mb: int = Field(default=1000, ge=100, le=100000)  # no new photo or video below this much free disk
    share_hours: float = Field(default=24.0, ge=0.25, le=720.0)  # a share link works this long
    # Phone notifications with a picture: the ntfy app fetches it from the robot itself (home Wi-Fi), so only the
    # link goes through ntfy. Off: the notification carries the link only.
    push_attach: bool = True
    ffmpeg_command: str = "ffmpeg"  # a name on PATH or an absolute path
    ffplay_command: str = "ffplay"  # plays a video from the gallery full screen
    # "Always recording" (littlebot/capture/buffer.py): the last ``buffer_minutes`` of video, in RAM only, thrown
    # away as it goes unless someone says "save that". The parent's choice is the setting
    # ``capture.always_recording`` (auto | on | off); ``buffer_enabled: false`` switches it off whatever that says.
    buffer_enabled: bool = True
    buffer_dir: str = Field(default="/dev/shm/littlebot-buffer", min_length=1, max_length=300)  # must be a RAM disk
    buffer_minutes: float = Field(default=3.0, ge=0.5, le=10.0)
    buffer_segment_seconds: int = Field(default=10, ge=2, le=30)  # the pieces it is cut into
    # It runs all the time the charger is in, so it must be light: 1280x720 at 30 pictures a second took a whole
    # core of the Pi 5, the Pi ran hot, its fan ran loud next to the microphone and LittleBot only heard a voice
    # from close up (measured on the robot, 2026-12-05). 960x540 at 15 is about a quarter of that work. A recording
    # someone asks for still uses video_width / video_fps.
    buffer_width: int = Field(default=960, ge=320, le=1920)  # 960x540 ...
    buffer_fps: int = Field(default=15, ge=5, le=30)  # ... at 15 pictures a second
    buffer_max_mb: int = Field(default=256, ge=16, le=2048)  # never more RAM than this: the oldest go first


class AndroidConfig(_Section):
    """Android (Waydroid) on LittleBot's screen (littlebot/android, docs/ANDROID_ON_PI.md), only while it is on the
    screen: as soon as it isn't, it is shut down and its 1 to 1.5 GB of memory comes back. Set up with
    scripts/setup_waydroid.sh.

    The parent's switch (dashboard Assistant page: ``android.enabled``) can turn it off; ``enabled: false`` here
    switches it off whatever the parent chose."""

    enabled: bool = True
    waydroid_command: str = "waydroid"  # a name on PATH or an absolute path
    systemctl_command: str = "systemctl"
    # Its window not in front (closed, or another window over it) for this long: Android is shut down.
    off_screen_seconds: float = Field(default=10.0, ge=2.0, le=600.0)
    # Its window must be in front by then (the first start takes a minute or two), else Android is shut down.
    start_timeout_seconds: float = Field(default=180.0, ge=30.0, le=900.0)
    # It starts only with this much memory free (MemAvailable, MB; it takes 1 to 1.5 GB) ...
    min_free_mb: int = Field(default=1200, ge=0, le=4096)
    # ... and is shut down if free memory falls under this while it runs (LittleBot comes first).
    min_free_mb_running: int = Field(default=250, ge=0, le=2048)
    # Android's window: the desktop window whose app id or title has this in it (any case).
    window_match: str = Field(default="waydroid", min_length=1, max_length=40)
    # Apps that "open <name>" opens in Android: the name -> the Android package. aosu: the doorbell cameras' app.
    apps: dict[str, str] = Field(default_factory=lambda: {"aosu": "com.glazero.android"})


class CallsConfig(_Section):
    """Video and voice calls through WhatsApp Web on LittleBot's screen (littlebot/calls, docs/CALLS.md): a Chromium
    window on web.whatsapp.com, linked once to the owner's own WhatsApp (a QR code), and only while it is on the
    screen: afterwards Chromium is shut down and its memory comes back. Uses the same Chromium as the videos
    (``media.browser_command``).

    The parent's switch (dashboard Assistant page: ``calls.enabled``) can turn it off; ``enabled: false`` here
    switches it off whatever the parent chose."""

    enabled: bool = True
    # Where Chromium keeps the WhatsApp sign-in (a saved, non-incognito profile, so the QR link survives), under
    # the data folder. "Sign out of WhatsApp on the robot" deletes it.
    profile_dir: str = Field(default="whatsapp-profile", min_length=1, max_length=120)
    # It starts only with this much memory free (MemAvailable, MB; Chromium with WhatsApp takes 400 to 700 MB) ...
    min_free_mb: int = Field(default=700, ge=0, le=4096)
    # ... and is shut down if free memory falls under this while it runs (LittleBot comes first).
    min_free_mb_running: int = Field(default=200, ge=0, le=2048)
    # WhatsApp open with no call and nobody touching it for this long: it is shut down.
    idle_seconds: float = Field(default=120.0, ge=20.0, le=3600.0)
    # Its window not in front (another window over it) for this long: it is shut down.
    off_screen_seconds: float = Field(default=10.0, ge=2.0, le=600.0)
    # WhatsApp's window: the desktop window whose app id or title has this in it (any case).
    window_match: str = Field(default="whatsapp", min_length=1, max_length=40)
    start_timeout_seconds: float = Field(default=30.0, ge=2.0, le=180.0)  # Chromium's DevTools must answer by then
    # WhatsApp must have shown its QR code or its chats by then, else LittleBot says it didn't load.
    load_timeout_seconds: float = Field(default=60.0, ge=5.0, le=600.0)
    # Linked, and WhatsApp's own "Loading your chats" page is up: LittleBot waits this long for the chats (the first
    # download after the QR code was scanned takes minutes on the Pi) before it says to try again later.
    sync_timeout_seconds: float = Field(default=900.0, ge=30.0, le=3600.0)
    zoom: float = Field(default=1.0, ge=0.5, le=2.0)  # the page drawn this much bigger (smaller: more fits)
    kiosk: bool | None = None  # full screen; None = on the robot (Raspberry Pi) only, a 1024x600 window elsewhere
    # Who can be called: the name as it is said -> the name as it appears in WhatsApp. The dashboard's list
    # (setting ``calls.contacts``) starts from this.
    contacts: dict[str, str] = Field(default_factory=dict)
    extra_args: list[str] = Field(default_factory=list)  # more Chromium switches
class DoorCameraConfig(_Section):
    """The Aosu doorbell / camera's live view on LittleBot's screen (littlebot/doorcam, docs/DOORBELL.md): Aosu has
    no stream LittleBot can read, so the Android phone with the Aosu app opens its live view (adb) and that phone's
    screen is mirrored (littlebot/mirror, scrcpy). By voice, from the dashboard, or by itself on a door alert.

    The parent's switch (``door_camera.enabled``, dashboard Assistant page) starts off: LittleBot works that phone.
    ``enabled: false`` here switches the feature off whatever the parent chose."""

    enabled: bool = True
    app_package: str = Field(default="com.glazero.android",  # the Aosu app (Google Play: "aosu", AosuLife)
                             pattern=r"^[A-Za-z][A-Za-z0-9_]*(\.[A-Za-z][A-Za-z0-9_]*)+$")
    # A view opened by a door alert closes by itself after this long; one asked for after max_minutes. Battery
    # cameras run down while their live view is open.
    auto_seconds: float = Field(default=45.0, ge=10.0, le=600.0)
    max_minutes: float = Field(default=5.0, ge=1.0, le=60.0)
    # After the app opens it gets this long before LittleBot looks for the camera's name on its screen to tap.
    app_start_seconds: float = Field(default=3.0, ge=0.5, le=20.0)
    # Taps when no camera's name can be found on the app's screen: [x, y] as parts of the phone's screen
    # (0.5, 0.3 = the middle, a third of the way down), one after the other. [] = none (the app as it opens).
    taps: list[tuple[float, float]] = Field(default_factory=list, max_length=5)

    @field_validator("taps")
    @classmethod
    def _taps_on_the_screen(cls, v: list[tuple[float, float]]) -> list[tuple[float, float]]:
        for x, y in v:
            if not (0.0 <= x <= 1.0 and 0.0 <= y <= 1.0):
                raise ValueError("each tap is [x, y] with both between 0 and 1 (parts of the phone's screen)")
        return v


class PowerConfig(_Section):
    """Running on the battery (littlebot/power, docs/POWER.md "Running on the battery").

    A battery monitor (an RP2040-Zero on a USB port, firmware/battery_monitor) measures the 2S pack. Without one
    (mains power) nothing changes: ``ctx.power`` reports "not fitted" and stays quiet. The parent's settings
    (``power.low_percent``, ``power.critical_percent``, ``power.announce_low``, ``power.shutdown_when_empty``) start
    from the values here."""

    # auto = a Waveshare UPS HAT (E) if one answers on I2C at start, else look for the monitor on the serial ports
    # (and keep looking); ups_hat_e = only the HAT (littlebot/power/ups_hat.py); simulated = a pretend pack
    # (desktop preview, the dashboard's Simulator); none = no battery, never look.
    monitor: Literal["auto", "ups_hat_e", "simulated", "none"] = "auto"
    i2c_bus: int = Field(default=1, ge=0, le=20)  # the UPS HAT's I2C bus and address
    i2c_address: int = Field(default=0x2D, ge=0x08, le=0x77)
    port: str | None = None  # a fixed port (e.g. /dev/serial/by-id/usb-MicroPython...); None = search port_globs
    port_globs: list[str] = Field(default_factory=lambda: ["/dev/serial/by-id/*", "/dev/ttyACM*"])
    probe_any_port: bool = False  # also try serial ports that don't look like an RP2040 (another USB vendor id)
    scan_seconds: float = Field(default=10.0, ge=1.0, le=600.0)  # no monitor: look again this often
    probe_seconds: float = Field(default=3.0, ge=1.0, le=30.0)  # a port must send a monitor line by then
    stale_seconds: float = Field(default=5.0, ge=2.0, le=120.0)  # no reading this long: reconnect
    # --- when to warn and act (percentages are the smoothed state of charge)
    low_percent: int = Field(default=20, ge=5, le=50)  # "I'm getting sleepy, please charge me" (once)
    critical_percent: int = Field(default=7, ge=2, le=20)  # goodbye and a clean shutdown
    critical_cell_volts: float = Field(default=3.3, ge=2.8, le=3.6)  # ...or a cell this low under load
    critical_sustain_seconds: float = Field(default=20.0, ge=0.0, le=300.0)  # held this long (not a load spike)
    low_sustain_seconds: float = Field(default=5.0, ge=0.0, le=300.0)
    hot_celsius: float = Field(default=50.0, ge=30.0, le=70.0)  # pack temperature: warn
    shutdown_celsius: float = Field(default=60.0, ge=35.0, le=80.0)  # ...and shut down cleanly
    hot_sustain_seconds: float = Field(default=10.0, ge=0.0, le=300.0)
    cold_charge_celsius: float = Field(default=0.0, ge=-10.0, le=10.0)  # charging below this: alert
    # --- the face's battery sign
    corner: bool = True  # a small battery percentage always in the face's top-left corner (not over cards/games)
    show_seconds: float = Field(default=4.0, ge=1.0, le=30.0)  # how long it shows (plugged in, asked)
    show_on_wake_below_percent: int = Field(default=30, ge=0, le=100)  # shown on waking from a doze below this
    publish_seconds: float = Field(default=5.0, ge=1.0, le=300.0)  # power.battery at most this often (+ changes)
    # --- shutting down: the Raspberry Pi is switched off only when allowed (None = on the Pi, never in the
    # desktop simulation); otherwise LittleBot says goodbye, goes to sleep and logs it loudly.
    allow_poweroff: bool | None = None
    poweroff_command: list[str] = Field(default_factory=lambda: ["systemctl", "--no-ask-password", "poweroff"])
    goodbye_wait_seconds: float = Field(default=15.0, ge=0.0, le=60.0)  # a live voice chat says goodbye first
    # --- deep sleep (littlebot/app/deep_sleep.py): switch the Raspberry Pi 5's USB sockets off meanwhile
    deep_sleep_usb_off: bool = True
    # --- the simulated pack (monitor: simulated)
    simulated_percent: float = Field(default=80.0, ge=0.0, le=100.0)
    simulated_drain_per_hour: float = Field(default=20.0, ge=0.0, le=1000.0)


class MediaConfig(_Section):
    # auto: Pi -> kiosk (if Chromium is installed), desktop -> browser, headless/offline -> none
    player: Literal["auto", "browser", "kiosk", "none"] = "auto"
    browser_command: str | None = None  # e.g. "chromium-browser"; None = autodetect
    session_limit_minutes: int = 15
    daily_limit_minutes: int = 30
    min_age_months_for_video: int = 18
    default_volume: float = 0.5
    max_volume: float = 0.8  # ceiling for the YouTube player volume (0..1)
    # Base URL the robot's own browser uses to reach the player page (the dashboard server).
    # None = http://127.0.0.1:<dashboard.port>
    player_base_url: str | None = None
    youtube_host: Literal["nocookie", "standard"] = "nocookie"  # youtube-nocookie.com or youtube.com embeds
    oembed_titles: bool = False  # look up missing titles via youtube.com/oembed (network call; off by default)
    max_items: int = 200  # allowlist size cap
    connect_timeout_seconds: float = 60.0  # stop if the player page never connects
    heartbeat_timeout_seconds: float = 15.0  # stop if a connected player page goes silent
    max_pause_minutes: float = 10.0  # a paused video gives the screen back after this long
    # A video paused for a chat ("Hey LittleBot" while it plays; the face shows meanwhile) that nobody asked
    # to carry on stops this long after the voice chat ended.
    chat_pause_minutes: float = Field(default=2.0, ge=0.0)
    limit_check_seconds: float = 1.0  # limit/timeout watchdog period while a session is active
    kiosk_close_delay_seconds: float = 1.5  # let the page fade out before the kiosk window closes
    kiosk_extra_args: list[str] = Field(default_factory=list)
    # YouTube search (no API key: yt-dlp's "ytsearch"). allow_search lets the AI find and play any
    # YouTube video when asked, not only the approved list (the time limits and age gate still apply).
    allow_search: bool = True
    search_results: int = 5
    search_timeout_seconds: float = 20.0
    ytdlp_command: str | None = None  # None = the yt_dlp module in LittleBot's Python, else yt-dlp on PATH


class ServoChannelConfig(_Section):
    # Angles are joint angles in degrees (0..180). See docs/modules/motion.md.
    # Validated by littlebot.motion.joints (invalid values disable motion, they never crash the app).
    # channel: the RP2040 base's servo number (v5: 0 head, 1 left arm, 2 right arm). A joint on any other
    # channel (head_tilt: v5 has no tilt servo) moves in the simulation only.
    channel: int
    neutral: float = 90.0
    min_angle: float = 45.0
    max_angle: float = 135.0
    max_speed_dps: float = 90.0  # degrees per second (also the speed the base's firmware ramps the servo at)
    max_accel_dps2: float = 200.0  # acceleration limit, degrees per second^2
    inverted: bool = False  # servo angle = 180 - joint angle (mirrored mounting)
    # Which limit a positive normalised gesture value moves toward: "raise" for arms,
    # "look to the robot's left" for the head (pan), "look up" for head_tilt.
    positive_toward: Literal["max", "min"] = "max"
    # Soft limits: look_at() and body language stay this many degrees inside min/max (gestures stay within
    # 85 % of the range anyway; parent slider moves may use the full, hard-clamped range).
    soft_margin_deg: float = 2.0


def _default_servos() -> dict[str, ServoChannelConfig]:
    # "head" is the PAN axis (turn left / right; name kept for compatibility), "head_tilt" the TILT axis
    # (nod up / down). A robot without one of them lists the others only (motion.servos replaces this whole map).
    # v5 has servos 0..2 only: head_tilt (channel 3) nods in the simulation and on the face, never on a servo.
    return {
        # Speeds are servo degrees a second (v5's head turns 2/3 as fast as its servo: 36:24 gears). The angles are
        # only a start: scripts/servo_setup.py measures a robot's own and writes them to config/local.yaml.
        "head": ServoChannelConfig(channel=0, neutral=90, min_angle=50, max_angle=130, max_speed_dps=120,
                                   max_accel_dps2=400),
        "left_arm": ServoChannelConfig(channel=1, neutral=20, min_angle=10, max_angle=150, max_speed_dps=150,
                                       max_accel_dps2=400),
        "right_arm": ServoChannelConfig(channel=2, neutral=160, min_angle=30, max_angle=170, max_speed_dps=150,
                                        max_accel_dps2=400, inverted=True, positive_toward="min"),
        "head_tilt": ServoChannelConfig(channel=3, neutral=90, min_angle=70, max_angle=110, max_speed_dps=60,
                                        max_accel_dps2=200),
    }


class LookConfig(_Section):
    """``motion.look``: how MotionAPI.look_at(x, y) turns a gaze target into head pan / tilt (eyes lead, head follows)."""

    # The camera sits in the head's top pod (hardware/enclosure_v2): x/y from vision are then relative to where the
    # head points now. false = a camera fixed to the body (x/y are absolute directions).
    camera_on_head: bool = True
    fov_h_deg: float = 70.0  # the camera's horizontal field of view: x 0..1 spans this many degrees
    fov_v_deg: float = 45.0  # ... vertical (y 0..1)
    # Eyes lead, head follows: the eyes take small shifts at once; the head turns only when the target stays more
    # than follow_offset (0..0.5 of the view) off-centre for longer than follow_after_seconds.
    follow_offset: float = 0.15
    follow_after_seconds: float = 0.25
    gain: float = 0.85  # fraction of the offset the head turns per follow (< 1: no overshoot)
    settle_seconds: float = 0.4  # after a head turn, wait this long (the camera catches up) before judging again
    speed: float = 1.0  # fraction of each head joint's max speed used by look_at moves
    # Servo degrees for one degree of the head's pan. v5's head turns through 36:24 gears: 1.5. (1.0: the servo
    # turns the head directly.) Without it every follow falls a third short and the head needs several turns.
    pan_gear_ratio: float = 1.5


class DriveConfig(_Section):
    """``motion.drive``: the wheels (littlebot/motion/drive.py). Off by default: the dashboard's Drive page, the
    voice tools (littlebot/skills/wheels.py) and anything else are refused until ``enabled``."""

    enabled: bool = False  # commands are refused while false
    # rp2040: v5's base, the RP2040 on the deck over the Pi's UART (firmware/base_controller, "D <l> <r>" lines).
    # The servos (motion.servo_output: rp2040) share that same connection.
    backend: Literal["mock", "rp2040"] = "mock"
    port: str = "/dev/ttyAMA0"  # rp2040: the Pi's UART (dtparam=uart0=on)
    top_speed_mm_s: float = 350.0  # rp2040: the firmware's max_mm_s, the wheel speed "D 100 100" asks for
    # rp2040: true when the base's left output drives the robot's right wheel (it turns right when told left)
    swap_wheels: bool = False
    max_linear_mps: float = 0.15  # forward / back speed limit (hard ceiling in code: 0.5)
    max_angular_dps: float = 60.0  # turning speed limit (hard ceiling: 180)
    max_linear_accel_mps2: float = 0.3  # speeds ramp at most this fast (no jerks, no tipping)
    max_angular_accel_dps2: float = 180.0
    cruise_linear_mps: float = 0.10  # forward(meters) / turn(degrees) use these speeds
    cruise_angular_dps: float = 45.0
    watchdog_seconds: float = 1.0  # an open-ended drive() stops unless re-sent within this long
    max_duration_seconds: float = 10.0  # no single command runs longer than this
    update_hz: float = 20.0  # control loop rate while moving (idle: no ticks)
    publish_hz: float = 5.0  # motion.drive events while moving
    wheel_base_m: float = 0.12  # distance between the two wheels (differential drive)


class MotionConfig(_Section):
    # The first key of two for anything that really moves (the wheels and the servos): false = everything is
    # simulated. The second key is a parent's arming on the dashboard ("ARM MOTORS", never remembered).
    physical_enabled: bool = False
    # The arms and the head's pan servo: off = simulated (the drawing moves, nothing else); rp2040 = the v5 base's
    # servo outputs, over the wheels' UART (needs motion.drive.backend: rp2040 and physical_enabled, then arming).
    servo_output: Literal["off", "rp2040"] = "off"
    update_hz: float = 50.0
    servos: dict[str, ServoChannelConfig] = Field(default_factory=_default_servos)
    positions_hz: float = 10.0  # motion.positions event rate while moving
    speed_scale: float = 1.0  # global slow-down factor for every movement (0 < x <= 1)
    # 1 to 2.5: the head and arms move this many times faster than their servos' max_speed_dps / max_accel_dps2 say
    # (never over 300 deg/s and 1200 deg/s2). For a robot whose measured servo config (config/local.yaml) is slow.
    speed_boost: float = 1.0
    min_move_seconds: float = 0.25  # no movement is ever shorter than this
    settle_seconds: float = 0.5  # hold at the assumed position after energising a joint, before moving
    stop_all_returns_to_neutral: bool = True  # parent STOP: halt smoothly, then drift slowly back to neutral
    homing_speed_factor: float = 0.4  # fraction of max speed used for that return to neutral
    # >0: the servos go limp this long after their last movement (0 = they hold, and draw current all the while from
    # the motor pack: the AAs emptied in a day, 2026-12-06). The arms then hang; the head's gears keep it in place.
    release_when_idle_seconds: float = 10.0
    # The motor pack (6 x AA, read by the base: littlebot/motion/pack.py): a reading this often (0 = never); under
    # pack_low_volts LittleBot says to charge it; under pack_empty_volts it switches the motors off (disarms).
    pack_check_seconds: float = Field(default=60.0, ge=0.0, le=3600.0)
    pack_low_volts: float = Field(default=6.6, ge=0.0, le=12.0)
    pack_empty_volts: float = Field(default=6.0, ge=0.0, le=12.0)
    # Body language (littlebot/motion/body.py): the conversation turned into gaze, nods and small gestures.
    # The face parts work without servos; the movements run on the simulator until real servos are armed.
    body_language: bool = True
    body_language_gap_seconds: float = 1.5  # at most one gesture (and one face nod) per this long
    idle_motion_seconds: float = 90.0  # a tiny idle shift about this often while nothing happens (0 = never)
    # Quiet while listening: the servos sit a few centimetres from the microphone, so while LittleBot listens for
    # someone's words (from the wake word until their turn has been heard) real servos start no movement: no
    # gesture, no head-follow turn. The eyes still look at the person. Simulated servos (no noise) are not held back.
    quiet_while_listening: bool = True
    look: LookConfig = Field(default_factory=LookConfig)
    drive: DriveConfig = Field(default_factory=DriveConfig)

    @field_validator("servo_output", mode="before")
    @classmethod
    def _off_is_off(cls, v: Any) -> Any:
        # YAML reads a bare `off` as false: `servo_output: off` means "off" here, as it reads.
        return "off" if v is False else v


class DashboardConfig(_Section):
    enabled: bool = True
    host: str = "127.0.0.1"  # localhost only by default
    port: int = 8765
    lan_access: bool = False  # explicit opt-in: binds 0.0.0.0 so phones on the LAN can connect
    show_setup_code_on_screen: bool = True  # first-run code on the robot's own screen (physical presence)
    session_hours: float = 12.0
    login_attempts_per_minute: int = 5
    # Extra names the dashboard answers to ("name" or "name:port"), e.g. a reverse proxy or SSH tunnel.
    # Always allowed: localhost / 127.0.0.1 / ::1, this machine's hostname and <hostname>.local and,
    # with lan_access, its LAN IP addresses. Anything else gets 400 (DNS-rebinding protection).
    allowed_hosts: list[str] = Field(default_factory=list)
    # Away from home through Tailscale (littlebot/dashboard/remote.py, docs/REMOTE.md): the dashboard stays on
    # 127.0.0.1 and `tailscale serve` passes on requests from the family's own Tailscale devices. auto: answer the
    # robot's <name>.ts.net while serve points at this port and Funnel is off; off: never.
    remote: Literal["auto", "off"] = "auto"
    remote_check_seconds: float = Field(default=60.0, ge=10.0, le=3600.0)  # how often Tailscale's state is read
    tailscale_command: str = Field(default="tailscale", min_length=1, max_length=300)


class ActivitiesConfig(_Section):
    time_scale: float = 1.0  # tests use small values to run scripts quickly
    caregiver_timeout_seconds: float = 45.0  # wait this long for caregiver confirmation
    record_history: bool = False  # optional, off by default
    # Extra folders of parent-authored activity YAML (relative paths are under data_dir).
    # Missing folders are ignored; built-in scripts always come from assets/activities.
    custom_dirs: list[str] = Field(default_factory=lambda: ["activities"])
    random_seed: int | None = None  # fixed seed = reproducible random choices (demos / tests)


class PrivacyConfig(_Section):
    camera_enabled: bool = True
    microphone_enabled: bool = True
    cloud_enabled: bool = False  # all cloud communication off until a parent enables it


class SystemConfig(_Section):
    sleep_after_idle_minutes: float = 10.0
    monitor_interval_seconds: float = 2.0
    # How much LittleBot keeps in memory (littlebot/core/memory.py, docs/PERFORMANCE.md "Memory profile").
    # auto: roomy on a 4 GB or bigger board, small on a 2 GB one. roomy keeps the recognition models loaded,
    # cards' pictures cached and face tracking at full rate with the browser open;
    # small lets them go to make room.
    memory: Literal["auto", "small", "roomy"] = "auto"
    backups: int = Field(default=7, ge=0, le=60)  # daily copies kept in data/backups (littlebot/core/backup.py); 0: none


class LittleBotConfig(BaseModel):
    model_config = ConfigDict(extra="forbid", validate_assignment=True)

    mode: Mode = Mode.SIMULATION
    data_dir: str = "data"
    robot_name: str = "LittleBot"
    logging: LoggingConfig = Field(default_factory=LoggingConfig)
    display: DisplayConfig = Field(default_factory=DisplayConfig)
    face: FaceConfig = Field(default_factory=FaceConfig)
    camera: CameraConfig = Field(default_factory=CameraConfig)
    vision: VisionConfig = Field(default_factory=VisionConfig)
    audio: AudioConfig = Field(default_factory=AudioConfig)
    wake: WakeConfig = Field(default_factory=WakeConfig)
    voices: VoicesConfig = Field(default_factory=VoicesConfig)
    ai: AIConfig = Field(default_factory=AIConfig)
    chatgpt: ChatGPTConfig = Field(default_factory=ChatGPTConfig)
    text: TextConfig = Field(default_factory=TextConfig)
    claude: ClaudeConfig = Field(default_factory=ClaudeConfig)
    info: InfoConfig = Field(default_factory=InfoConfig)
    traffic: TrafficConfig = Field(default_factory=TrafficConfig)
    assistant: AssistantConfig = Field(default_factory=AssistantConfig)
    skills: SkillsConfig = Field(default_factory=SkillsConfig)
    voice_games: VoiceGamesConfig = Field(default_factory=VoiceGamesConfig)
    screens: ScreensConfig = Field(default_factory=ScreensConfig)
    browser: BrowserConfig = Field(default_factory=BrowserConfig)
    mirror: MirrorConfig = Field(default_factory=MirrorConfig)
    nanit: NanitConfig = Field(default_factory=NanitConfig)
    homecams: HomeCamsConfig = Field(default_factory=HomeCamsConfig)
    capture: CaptureConfig = Field(default_factory=CaptureConfig)
    android: AndroidConfig = Field(default_factory=AndroidConfig)
    calls: CallsConfig = Field(default_factory=CallsConfig)
    door_camera: DoorCameraConfig = Field(default_factory=DoorCameraConfig)
    decide: DecideConfig = Field(default_factory=DecideConfig)
    power: PowerConfig = Field(default_factory=PowerConfig)
    media: MediaConfig = Field(default_factory=MediaConfig)
    motion: MotionConfig = Field(default_factory=MotionConfig)
    dashboard: DashboardConfig = Field(default_factory=DashboardConfig)
    activities: ActivitiesConfig = Field(default_factory=ActivitiesConfig)
    privacy: PrivacyConfig = Field(default_factory=PrivacyConfig)
    system: SystemConfig = Field(default_factory=SystemConfig)

    # Secrets: populated from environment / .env only, never from YAML.
    anthropic_api_key: SecretStr | None = Field(default=None, exclude=True)
    openai_api_key: SecretStr | None = Field(default=None, exclude=True)
    typesafe_api_key: SecretStr | None = Field(default=None, exclude=True)  # Jev (littlebot/decide)
    # The fast voice pipeline's speech services and the smart home (littlebot/assistant, littlebot/skills/home.py).
    deepgram_api_key: SecretStr | None = Field(default=None, exclude=True)
    cartesia_api_key: SecretStr | None = Field(default=None, exclude=True)
    assemblyai_api_key: SecretStr | None = Field(default=None, exclude=True)
    elevenlabs_api_key: SecretStr | None = Field(default=None, exclude=True)
    fish_api_key: SecretStr | None = Field(default=None, exclude=True)
    dashscope_api_key: SecretStr | None = Field(default=None, exclude=True)  # Qwen TTS (Alibaba Cloud Model Studio)
    home_assistant_token: SecretStr | None = Field(default=None, exclude=True)
    # The traffic services (littlebot/info/traffic.py, docs/TRAFFIC.md): either one is enough.
    google_maps_api_key: SecretStr | None = Field(default=None, exclude=True)
    tomtom_api_key: SecretStr | None = Field(default=None, exclude=True)
    # The calendar's secret iCal address(es) and the phone notifications' ntfy topic (littlebot/skills/agenda.py,
    # push.py): not API keys, but anyone who has them can read the calendar / the notifications.
    calendar_ics_url: SecretStr | None = Field(default=None, exclude=True)
    ntfy_topic: SecretStr | None = Field(default=None, exclude=True)

    @field_validator("mode", mode="before")
    @classmethod
    def _lower_mode(cls, v: Any) -> Any:
        return v.lower() if isinstance(v, str) else v

    @property
    def data_path(self) -> Path:
        p = Path(self.data_dir).expanduser()
        return p if p.is_absolute() else PROJECT_ROOT / p

    @property
    def is_offline(self) -> bool:
        return self.mode == Mode.OFFLINE

    def public_dict(self) -> dict[str, Any]:
        """Config as a plain dict with secrets removed (safe for logs / dashboard)."""
        d = self.model_dump(mode="json")
        d["has_anthropic_key"] = bool(self.anthropic_api_key and self.anthropic_api_key.get_secret_value())
        d["has_openai_key"] = bool(self.openai_api_key and self.openai_api_key.get_secret_value())
        d["has_typesafe_key"] = bool(self.typesafe_api_key and self.typesafe_api_key.get_secret_value())
        for name, _env, _file in EXTRA_KEYS:
            key = getattr(self, name)
            d[f"has_{name}"] = bool(key and key.get_secret_value())
        return d

    def secret(self, name: str) -> str:
        """The key ``name`` (e.g. "deepgram_api_key") as a plain string, "" when unset. Never log it."""
        key = getattr(self, name, None)
        return key.get_secret_value() if isinstance(key, SecretStr) else ""


# ---------------------------------------------------------------------------
# Loading helpers
# ---------------------------------------------------------------------------

# (config attribute, environment variable, key file under data_dir): the rethink's keys, read like the Anthropic one
# (the environment / .env first, else a file only the robot's user can read).
EXTRA_KEYS: tuple[tuple[str, str, str], ...] = (
    ("deepgram_api_key", "DEEPGRAM_API_KEY", "deepgram_api_key"),
    ("cartesia_api_key", "CARTESIA_API_KEY", "cartesia_api_key"),
    ("assemblyai_api_key", "ASSEMBLYAI_API_KEY", "assemblyai_api_key"),
    ("elevenlabs_api_key", "ELEVENLABS_API_KEY", "elevenlabs_api_key"),
    ("fish_api_key", "FISH_API_KEY", "fish_api_key"),
    ("dashscope_api_key", "DASHSCOPE_API_KEY", "dashscope_api_key"),
    ("home_assistant_token", "HOME_ASSISTANT_TOKEN", "home_assistant_token"),
    ("google_maps_api_key", "GOOGLE_MAPS_API_KEY", "google_maps_api_key"),
    ("tomtom_api_key", "TOMTOM_API_KEY", "tomtom_api_key"),
    ("calendar_ics_url", "CALENDAR_ICS_URL", "calendar_ics_url"),
    ("ntfy_topic", "NTFY_TOPIC", "ntfy_topic"),
)


def read_key_file(path: Path) -> str | None:
    """An API key kept in a file (one line), only when the file is the robot user's alone (chmod 600): a key
    others could read is ignored, with a warning that never says what is in it."""
    try:
        st = path.stat()
    except OSError:
        return None
    if st.st_mode & 0o077:
        logging.getLogger("littlebot.config").warning(
            "%s is readable by other users (mode %o): not used; run chmod 600 on it", path.name, st.st_mode & 0o777)
        return None
    try:
        key = path.read_text(encoding="utf-8").strip()
    except (OSError, UnicodeDecodeError):
        return None
    return key.splitlines()[0].strip() if key else None


def deep_merge(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    out = copy.deepcopy(base)
    for k, v in (override or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = deep_merge(out[k], v)
        else:
            out[k] = copy.deepcopy(v)
    return out


def _read_yaml(path: Path) -> dict[str, Any]:
    if not path.is_file():
        return {}
    with path.open("r", encoding="utf-8") as fh:
        data = yaml.safe_load(fh) or {}
    if not isinstance(data, dict):
        raise ValueError(f"Config file {path} must contain a mapping at the top level")
    return data


def load_dotenv(path: Path, environ: dict[str, str] | None = None) -> dict[str, str]:
    """Minimal .env parser (KEY=VALUE lines). A set (non-empty) environment variable wins. A key listed twice
    takes its last non-empty value, so ``echo 'OPENAI_API_KEY=sk-...' >> .env`` works even when the file
    copied from .env.example already has an empty ``OPENAI_API_KEY=`` line."""
    env = os.environ if environ is None else environ
    loaded: dict[str, str] = {}
    if not path.is_file():
        return loaded
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        if line.startswith("export "):
            line = line[len("export "):]
        key, _, value = line.partition("=")
        key, value = key.strip(), value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "'\"":
            value = value[1:-1]
        if not key or (env.get(key) and key not in loaded):
            continue  # set before this file was read
        if value or key not in loaded:
            env[key] = value
            loaded[key] = value
    return loaded


def _coerce_env_value(raw: str) -> Any:
    try:
        return yaml.safe_load(raw)
    except yaml.YAMLError:
        return raw


def env_overrides(environ: dict[str, str] | None = None) -> dict[str, Any]:
    env = os.environ if environ is None else environ
    out: dict[str, Any] = {}
    for key, raw in env.items():
        if not key.startswith(ENV_PREFIX):
            continue
        parts = [p.lower() for p in key[len(ENV_PREFIX):].split("__") if p]
        if not parts:
            continue
        node = out
        for p in parts[:-1]:
            node = node.setdefault(p, {})
        node[parts[-1]] = _coerce_env_value(raw)
    return out


# What a config/local.yaml written for the old 3.5" MPI3508 screen (from config/hardware.example.yaml before
# the 7" screen) says, and what the 7" 1024x600 screen needs instead. Left as they were, they would draw the
# screen as a 3:2 face with bars at the sides and ask the 7" panel for a squashed 720x480 mode.
OLD_SCREEN_SIZE = (480, 320)
OLD_SCREEN_MODE = "720x480@60"


def migrate_local(local: dict[str, Any]) -> dict[str, Any]:
    """``local`` (config/local.yaml) with the old 3.5" screen's display values replaced by the 7" screen's,
    with a warning that says how to tidy the file. Anything else, or other display values, is kept."""
    display = local.get("display") if isinstance(local, dict) else None
    if not isinstance(display, dict):
        return local
    fixed = dict(display)
    said: list[str] = []
    new = DisplayConfig()
    # Each on its own: half tidied (width removed, height still 320) must not make a 1024x320 screen.
    for key, old in (("width", OLD_SCREEN_SIZE[0]), ("height", OLD_SCREEN_SIZE[1])):
        try:
            value = int(display[key]) if key in display else None
        except (TypeError, ValueError):
            value = None
        if value == old:
            fixed[key] = getattr(new, key)
            said.append(f"display.{key} {old}")
    if str(display.get("output_mode") or "").strip() == OLD_SCREEN_MODE:
        fixed["output_mode"] = f"{new.width}x{new.height}@60"
        said.append(f"display.output_mode {OLD_SCREEN_MODE}")
    if not said:
        return local
    logging.getLogger("littlebot.config").warning(
        "config/local.yaml has the old 3.5\" screen's %s: using the 7\" screen's values instead (%dx%d). Remove those "
        "lines (scripts/set_config.py --unset display.width, display.height, display.output_mode) to stop this "
        "warning.", ", ".join(said), fixed.get("width", new.width), fixed.get("height", new.height))
    return {**local, "display": fixed}


# Settings of the old PCA9685 servo board (before v5's RP2040 base drove the servos). A robot's config/local.yaml
# may still have them: they are dropped with a warning instead of stopping LittleBot from starting.
RETIRED_MOTION_KEYS = ("backend", "i2c_bus", "i2c_address", "pwm_frequency", "calibration_file")
RETIRED_SERVO_KEYS = ("min_pulse_us", "max_pulse_us")


def drop_retired_motion_keys(data: dict[str, Any]) -> dict[str, Any]:
    """``data`` without the old servo board's motion settings (and ``motion.drive.backend: motor_hat``, a placeholder
    that never drove anything, read as ``mock``), with one warning naming what was ignored."""
    motion = data.get("motion") if isinstance(data, dict) else None
    if not isinstance(motion, dict):
        return data
    fixed = dict(motion)
    said = [f"motion.{k}" for k in RETIRED_MOTION_KEYS if k in fixed]
    for k in RETIRED_MOTION_KEYS:
        fixed.pop(k, None)
    servos = fixed.get("servos")
    if isinstance(servos, dict):
        new_servos = {}
        for name, entry in servos.items():
            if isinstance(entry, dict) and any(k in entry for k in RETIRED_SERVO_KEYS):
                said.extend(f"motion.servos.{name}.{k}" for k in RETIRED_SERVO_KEYS if k in entry)
                entry = {k: v for k, v in entry.items() if k not in RETIRED_SERVO_KEYS}
            new_servos[name] = entry
        fixed["servos"] = new_servos
    drive = fixed.get("drive")
    if isinstance(drive, dict) and drive.get("backend") == "motor_hat":
        fixed["drive"] = {**drive, "backend": "mock"}
        said.append("motion.drive.backend motor_hat")
    if not said:
        return data
    logging.getLogger("littlebot.config").warning(
        "ignoring the old servo board's settings: %s (v5 moves the servos through the RP2040 base: "
        "motion.servo_output). Remove them from config/local.yaml (scripts/set_config.py --unset <key>) to stop this "
        "warning.", ", ".join(said))
    return {**data, "motion": fixed}


# The old push-to-talk voice's settings (brain/conversation.py, removed when the AI voice became the only voice). A
# config/local.yaml (or a LITTLEBOT__AI__... variable) that still sets one is not an error: it is ignored, with one
# note in the log saying which.
RETIRED_AI_KEYS = frozenset({
    "provider", "anthropic_model", "openai_model", "timeout_seconds", "max_output_tokens", "max_requests_per_hour",
    "max_requests_per_day", "daily_budget_usd", "store_transcripts", "anthropic_effort", "anthropic_thinking",
    "thinking_headroom_tokens", "anthropic_base_url", "openai_base_url", "price_per_mtok", "context_turns",
    "context_ttl_seconds", "max_input_chars", "listen_timeout_seconds", "say_didnt_hear", "reply_to_utterance_events",
    "share_interests",
})


def drop_retired(data: dict[str, Any]) -> dict[str, Any]:
    """``data`` without the retired ``ai.*`` keys (RETIRED_AI_KEYS), with a log note naming any it had."""
    ai = data.get("ai") if isinstance(data, dict) else None
    if not isinstance(ai, dict):
        return data
    old = sorted(k for k in ai if k in RETIRED_AI_KEYS)
    if not old:
        return data
    logging.getLogger("littlebot.config").info(
        "config: ignoring settings of the old push-to-talk voice, which was removed: %s. The AI voice "
        "(assistant.*, claude.*) is used instead; remove them with scripts/set_config.py --unset to stop this note.",
        ", ".join(f"ai.{k}" for k in old))
    return {**data, "ai": {k: v for k, v in ai.items() if k not in RETIRED_AI_KEYS}}


def load_config(
    mode: str | Mode | None = None,
    config_file: str | Path | None = None,
    overrides: dict[str, Any] | None = None,
    config_dir: Path | None = None,
    environ: dict[str, str] | None = None,
    use_dotenv: bool = True,
    include_local: bool = True,
) -> LittleBotConfig:
    """Build the effective configuration. See module docstring for layering."""
    cdir = config_dir or CONFIG_DIR
    env = dict(os.environ) if environ is None else dict(environ)
    if use_dotenv:
        load_dotenv(PROJECT_ROOT / ".env", env)

    data: dict[str, Any] = _read_yaml(cdir / "default.yaml")
    chosen = mode or env.get("LITTLEBOT_MODE") or data.get("mode") or Mode.SIMULATION.value
    chosen = Mode(chosen.value if isinstance(chosen, Mode) else str(chosen).lower())
    data = deep_merge(data, _read_yaml(cdir / f"{chosen.value}.yaml"))
    if include_local:
        data = deep_merge(data, migrate_local(_read_yaml(cdir / "local.yaml")))
    if config_file:
        data = deep_merge(data, _read_yaml(Path(config_file)))
    data = deep_merge(data, env_overrides(env))
    if overrides:
        data = deep_merge(data, overrides)
    data["mode"] = chosen.value
    # Secrets never come from YAML.
    data.pop("anthropic_api_key", None)
    data.pop("openai_api_key", None)
    data.pop("typesafe_api_key", None)
    for name, _env, _file in EXTRA_KEYS:
        data.pop(name, None)
    data = drop_retired_motion_keys(data)

    cfg = LittleBotConfig.model_validate(drop_retired(data))
    if chosen != Mode.OFFLINE:
        from littlebot.core import keys  # noqa: PLC0415 - it uses this module's file helpers

        # The API keys (littlebot/core/keys.py): saved on the dashboard, else the environment / .env, else data/<file>.
        keys.load_into(cfg, env)
        for name, env_name, file_name in EXTRA_KEYS:
            if name in keys.ATTRS:
                continue
            value = env.get(env_name) or read_key_file(cfg.data_path / file_name)
            if value:
                setattr(cfg, name, SecretStr(value))
    if chosen == Mode.OFFLINE:
        # Offline demo: never touch the network, whatever the overrides say.
        cfg.privacy.cloud_enabled = False
    return cfg
