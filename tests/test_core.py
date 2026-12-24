"""Unit tests for the core foundation: config, events, state, arbiter, settings, storage."""

from __future__ import annotations

import asyncio
import sqlite3
import threading
import time

import pytest

from littlebot.core.arbiter import Priority, Resource, ResourceArbiter
from littlebot.core.config import Mode, env_overrides, load_config, load_dotenv
from littlebot.core.events import EventBus, Topics, collect
from littlebot.core.state import RobotState, StateManager
from littlebot.core.storage import Database
from littlebot.core.settings import Settings, age_months_from_profile, build_defaults
from littlebot.safety.policy import AgePolicy, age_group_for
from littlebot.testing import make_test_config, make_test_context

import datetime as dt


# ----------------------------------------------------------------- config
@pytest.mark.parametrize(("section", "name", "written", "meant"), [
    ("audio", "ears", "off", "off"), ("audio", "ears", "on", "auto"), ("audio", "echo_cancel", "on", "on"),
    ("dashboard", "remote", "off", "off"), ("dashboard", "enabled", "off", False), ("wake", "oww_mode", "off", "off"),
    ("motion", "servo_output", "off", "off"), ("decide", "provider", "off", "off"),
])
def test_on_and_off_are_words_where_a_setting_is_one_of_a_few(tmp_path, section, name, written, meant):
    """YAML reads a bare ``off`` as false: written by hand (as the docs say), it kept LittleBot from starting."""
    (tmp_path / "local.yaml").write_text(f"{section}:\n  {name}: {written}\n")
    cfg = load_config("simulation", config_dir=tmp_path, environ={}, use_dotenv=False)
    assert getattr(getattr(cfg, section), name) == meant


def test_every_setting_that_can_be_off_takes_the_word():
    from littlebot.core.config import LittleBotConfig, _choices

    tried = []
    for section, field in LittleBotConfig.model_fields.items():
        for name, setting in getattr(field.annotation, "model_fields", {}).items():
            if "off" in _choices(setting.annotation):
                assert getattr(field.annotation(**{name: False}), name) == "off", f"{section}.{name}"
                tried.append(name)
    assert len(tried) >= 7
    with pytest.raises(ValueError):  # and nothing else is guessed
        load_config("simulation", environ={}, use_dotenv=False, include_local=False,
                    overrides={"motion": {"servo_output": True}})


def test_an_old_3in5_local_yaml_gets_the_7in_screen(tmp_path, caplog):
    """A config/local.yaml written for the 3.5" MPI3508 (480x320, a 720x480 mode) would squash the 7" screen."""
    import logging
    import shutil

    from littlebot.core.config import CONFIG_DIR, migrate_local

    for name in ("default.yaml", "pi.yaml"):
        shutil.copy(CONFIG_DIR / name, tmp_path / name)
    (tmp_path / "local.yaml").write_text("display:\n  width: 480\n  height: 320\n  output_mode: \"720x480@60\"\n"
                                         "  idle_fps: 12\n")
    with caplog.at_level(logging.WARNING, logger="littlebot.config"):
        cfg = load_config("pi", config_dir=tmp_path, environ={}, use_dotenv=False)
    assert (cfg.display.width, cfg.display.height, cfg.display.output_mode) == (1024, 600, "1024x600@60")
    assert cfg.display.idle_fps == 12  # the rest of local.yaml still counts
    assert any("old 3.5" in r.getMessage() and "--unset" in r.getMessage() for r in caplog.records)
    half = migrate_local({"display": {"height": 320, "fps": 25}})  # width already removed, height not yet
    assert half["display"] == {"height": 600, "fps": 25}
    assert load_config("pi", config_dir=tmp_path, environ={}, use_dotenv=False,
                       overrides=None).display.height == 600
    kept = {"display": {"width": 800, "height": 480, "output_mode": None}}
    assert migrate_local(kept) == kept  # a screen chosen on purpose is left alone
    assert migrate_local({"audio": {}}) == {"audio": {}}


def test_an_old_servo_board_local_yaml_still_starts_and_keeps_the_wheels(tmp_path, caplog):
    """v5 drives the servos through the RP2040 base: a robot's local.yaml from the PCA9685 days (motion.backend,
    calibration_file, pulse widths, the motor_hat placeholder) must not stop LittleBot from starting."""
    import logging
    import shutil

    from littlebot.core.config import CONFIG_DIR

    for name in ("default.yaml", "pi.yaml"):
        shutil.copy(CONFIG_DIR / name, tmp_path / name)
    (tmp_path / "local.yaml").write_text(
        "motion:\n  backend: mock\n  physical_enabled: true\n  i2c_address: 0x40\n  pwm_frequency: 50\n"
        "  calibration_file: config/calibration.yaml\n  servos:\n    head: {channel: 0, min_pulse_us: 600}\n")
    with caplog.at_level(logging.WARNING, logger="littlebot.config"):
        cfg = load_config("pi", config_dir=tmp_path, environ={}, use_dotenv=False)
    assert cfg.motion.physical_enabled is True and cfg.motion.servo_output == "off"
    assert cfg.motion.drive.backend == "rp2040" and cfg.motion.drive.enabled is True  # the wheels as before
    said = " ".join(r.getMessage() for r in caplog.records)
    assert "motion.backend" in said and "motion.servos.head.min_pulse_us" in said and "--unset" in said
    (tmp_path / "local.yaml").write_text("motion:\n  servo_output: off\n  drive:\n    backend: motor_hat\n")
    cfg = load_config("pi", config_dir=tmp_path, environ={}, use_dotenv=False)
    assert cfg.motion.servo_output == "off" and cfg.motion.drive.backend == "mock"  # YAML's bare off is "off"


def test_default_config_loads_for_every_mode():
    for mode in ("simulation", "pi", "offline"):
        cfg = load_config(mode, environ={}, use_dotenv=False, include_local=False)
        assert cfg.mode == Mode(mode)
        assert cfg.display.width == 1024 and cfg.display.height == 600  # the 7" screen
        assert cfg.motion.physical_enabled is False
        assert cfg.dashboard.host == "127.0.0.1"
        assert cfg.dashboard.lan_access is False
        assert cfg.privacy.cloud_enabled is False


def test_env_overrides_are_typed():
    env = {"LITTLEBOT__DASHBOARD__PORT": "9000", "LITTLEBOT__DISPLAY__FULLSCREEN": "true", "OTHER": "x"}
    assert env_overrides(env) == {"dashboard": {"port": 9000}, "display": {"fullscreen": True}}
    cfg = load_config("simulation", environ=env, use_dotenv=False, include_local=False)
    assert cfg.dashboard.port == 9000 and cfg.display.fullscreen is True


def test_secrets_come_from_env_only_and_are_hidden():
    cfg = load_config("simulation", environ={"ANTHROPIC_API_KEY": "sk-ant-secret"}, use_dotenv=False,
                      include_local=False, overrides={"anthropic_api_key": "from-yaml"})
    assert cfg.anthropic_api_key is not None
    assert cfg.anthropic_api_key.get_secret_value() == "sk-ant-secret"
    public = cfg.public_dict()
    assert "sk-ant-secret" not in repr(public)
    assert public["has_anthropic_key"] is True and public["has_openai_key"] is False


def test_offline_mode_forces_cloud_off_and_ignores_keys():
    cfg = load_config("offline", environ={"OPENAI_API_KEY": "sk-x"}, use_dotenv=False, include_local=False,
                      overrides={"privacy": {"cloud_enabled": True}, "ai": {"provider": "openai"}})
    assert cfg.privacy.cloud_enabled is False
    assert not hasattr(cfg.ai, "provider")  # the old voice's ai.provider is ignored, not an error
    assert cfg.openai_api_key is None


def test_invalid_config_is_rejected():
    with pytest.raises(Exception):
        load_config("simulation", environ={}, use_dotenv=False, include_local=False,
                    overrides={"display": {"not_a_field": 1}})


def test_dotenv_parser(tmp_path):
    f = tmp_path / ".env"
    f.write_text("# comment\nA=1\nexport B='two'\nC=\"3\"\nbad line\n")
    env: dict[str, str] = {"A": "keep"}
    load_dotenv(f, env)
    assert env == {"A": "keep", "B": "two", "C": "3"}


def test_dotenv_key_added_below_the_empty_example_line(tmp_path):
    # .env copied from .env.example has "OPENAI_API_KEY=", then the key is appended with echo >>
    f = tmp_path / ".env"
    f.write_text("OPENAI_API_KEY=\nTYPESAFE_API_KEY=ts-1\nOPENAI_API_KEY=sk-new\nTYPESAFE_API_KEY=\n"
                 "ANTHROPIC_API_KEY=sk-ant\nX=file\n")
    env: dict[str, str] = {"ANTHROPIC_API_KEY": "", "X": "kept"}  # an empty variable doesn't block the file
    load_dotenv(f, env)
    assert env == {"OPENAI_API_KEY": "sk-new", "TYPESAFE_API_KEY": "ts-1", "ANTHROPIC_API_KEY": "sk-ant",
                   "X": "kept"}
    cfg = load_config("simulation", environ=env, use_dotenv=False, include_local=False)
    assert cfg.openai_api_key.get_secret_value() == "sk-new"


# ----------------------------------------------------------------- events
def test_bus_patterns_and_cancel():
    bus = EventBus()
    seen = collect(bus, ["vision.*"])
    sub = bus.subscribe("state.changed", lambda e: seen.append(e))
    bus.publish("vision.faces", {"faces": []})
    bus.publish("state.changed", {"new": "IDLE"})
    sub.cancel()
    bus.publish("state.changed", {"new": "IDLE"})
    bus.publish("audio.x")
    assert [e.topic for e in seen] == ["vision.faces", "state.changed"]


def test_bus_isolates_failing_subscribers():
    bus = EventBus()
    good: list[str] = []
    bus.subscribe("*", lambda e: 1 / 0)
    bus.subscribe("*", lambda e: good.append(e.topic))
    bus.publish("x.y")
    assert good == ["x.y"]


def test_queue_subscription_is_bounded():
    bus = EventBus()
    q = bus.subscribe_queue("*", maxsize=3)
    for i in range(5):
        bus.publish("t", {"i": i})
    items = q.drain()
    assert [e.data["i"] for e in items] == [2, 3, 4]
    assert q.dropped == 2


async def test_wait_for_from_other_thread():
    bus = EventBus()
    threading.Timer(0.05, lambda: bus.publish("audio.utterance", {"text": "hi"})).start()
    ev = await bus.wait_for("audio.*", timeout=2)
    assert ev is not None and ev.data["text"] == "hi"
    assert await bus.wait_for("never", timeout=0.05) is None


async def test_async_subscription_runs_on_loop():
    bus = EventBus()
    got = asyncio.Event()

    async def handler(_e):
        got.set()

    bus.subscribe_async("x", handler)
    threading.Thread(target=lambda: bus.publish("x")).start()
    await asyncio.wait_for(got.wait(), 2)


# ----------------------------------------------------------------- state
def test_state_transitions_and_events():
    bus = EventBus()
    seen = collect(bus, [Topics.STATE_CHANGED])
    sm = StateManager(bus)
    assert sm.state == RobotState.IDLE
    assert sm.transition(RobotState.LISTENING, "ptt")
    assert sm.transition(RobotState.THINKING)
    assert sm.transition(RobotState.SPEAKING)
    assert sm.transition(RobotState.THINKING, "follow-up")  # SPEAKING -> THINKING allowed
    assert sm.transition(RobotState.IDLE)
    assert seen[0].data["new"] == "LISTENING" and seen[0].data["face_state"] == "listening"


def test_invalid_transition_rejected_and_force():
    sm = StateManager(EventBus())
    sm.transition(RobotState.PLAYING_MEDIA)
    assert not sm.transition(RobotState.THINKING)
    assert sm.state == RobotState.PLAYING_MEDIA
    assert sm.transition(RobotState.THINKING, force=True)
    sm.transition(RobotState.ERROR, "boom")
    assert sm.snapshot()["last_error"] == "boom"
    assert not sm.transition(RobotState.LISTENING)
    assert sm.transition(RobotState.IDLE, "recovered")


def test_release_only_if_still_in_expected_state():
    sm = StateManager(EventBus())
    sm.transition(RobotState.PLAYING_ACTIVITY)
    sm.transition(RobotState.PLAYING_MEDIA)
    assert not sm.release(RobotState.PLAYING_ACTIVITY)
    assert sm.state == RobotState.PLAYING_MEDIA
    assert sm.release(RobotState.PLAYING_MEDIA)
    assert sm.state == RobotState.IDLE


# ----------------------------------------------------------------- arbiter
def test_arbiter_priority_and_preemption():
    arb = ResourceArbiter()
    preempted: list[str] = []
    a = arb.acquire("activity", [Resource.FACE, Resource.AUDIO_OUT], Priority.ACTIVITY,
                    on_preempt=lambda lease, by: preempted.append(by))
    assert a is not None
    assert arb.acquire("conversation", [Resource.AUDIO_OUT], Priority.CONVERSATION) is None
    m = arb.acquire("media", [Resource.SCREEN, Resource.AUDIO_OUT], Priority.MEDIA)
    assert m is not None and preempted == ["media"] and not a.active
    assert arb.is_free(Resource.FACE)
    m.release()
    assert arb.snapshot()["audio_out"] is None


def test_arbiter_preempt_all():
    arb = ResourceArbiter()
    hits: list[str] = []
    arb.acquire("a", ["face"], 10, on_preempt=lambda l, by: hits.append(l.owner))
    arb.acquire("b", ["screen"], 10, on_preempt=lambda l, by: hits.append(l.owner))
    owners = arb.preempt_all("parent")
    assert sorted(owners) == ["a", "b"] and sorted(hits) == ["a", "b"]
    assert all(v is None for v in arb.snapshot().values())


# ----------------------------------------------------------------- storage/settings
def test_settings_persist_and_validate(tmp_path):
    db_path = tmp_path / "s.db"
    cfg = make_test_config()
    bus = EventBus()
    seen = collect(bus, [Topics.SETTINGS_CHANGED])
    s = Settings(Database(db_path), bus, build_defaults(cfg))
    s.set("audio.volume", "0.3")
    s.set("privacy.camera_enabled", "off")
    s.set("motion.physical_armed", True)
    with pytest.raises(KeyError):
        s.set("no.such.key", 1)
    with pytest.raises(ValueError):
        s.set("audio.volume", "loud")
    assert len(seen) == 3
    s2 = Settings(Database(db_path), EventBus(), build_defaults(cfg))
    assert s2.get("audio.volume") == 0.3
    assert s2.get("privacy.camera_enabled") is False
    assert s2.get("motion.physical_armed") is False  # never persisted


def test_a_switch_works_even_when_it_cannot_be_saved(tmp_path, caplog):
    """A full, worn-out or read-only memory card: "camera off" must count at once, and be kept as soon as it can be."""
    cfg, bus = make_test_config(), EventBus()
    db = Database(tmp_path / "s.db")
    s = Settings(db, bus, build_defaults(cfg))
    s.set("audio.volume", 0.3)
    seen = collect(bus, [Topics.SETTINGS_CHANGED])
    db.execute("PRAGMA query_only=ON")  # what a card that turned read-only does to every write
    assert s.set("privacy.camera_enabled", False) is False and s.reset("audio.volume") == cfg.audio.speaker.volume
    s.set("night.enabled", True)
    s.set("night.enabled", False)
    assert s.get("privacy.camera_enabled") is False and [e.get("key") for e in seen].count("privacy.camera_enabled") == 1
    assert s.is_stored("privacy.camera_enabled") and not s.is_stored("audio.volume")
    assert "readonly" in (s.save_again() or "") and caplog.text.count("can't be saved") == 1

    def after_a_restart() -> Settings:
        return Settings(Database(tmp_path / "s.db"), EventBus(), build_defaults(cfg))

    assert after_a_restart().get("privacy.camera_enabled") is True  # (nothing was kept yet)
    db.execute("PRAGMA query_only=OFF")
    assert s.save_again() is None and s.save_again() is None
    again = after_a_restart()
    assert again.get("privacy.camera_enabled") is False and again.get("night.enabled") is False
    assert not again.is_stored("audio.volume")  # the reset is kept as one: the config file's value counts again
    db.close()
    with pytest.raises(sqlite3.ProgrammingError):  # closed is no memory card's fault
        s.set("audio.volume", 0.4)


def test_what_is_saved_is_what_counts(tmp_path):
    """Two changes at the same time, and one that is tried again: the last value is the one that is kept."""
    db = Database(tmp_path / "s.db")
    s = Settings(db, EventBus(), build_defaults(make_test_config()))
    write, slow = db.kv_set, threading.Event()

    def kv_set(key, value):
        if threading.current_thread().name == "slow":
            slow.set()
            time.sleep(0.05)
        write(key, value)

    db.kv_set = kv_set
    late = threading.Thread(target=s.set, args=("audio.volume", 0.2), name="slow")
    late.start()
    assert slow.wait(5)
    s.set("audio.volume", 0.9)
    late.join(5)
    assert s.get("audio.volume") == 0.9 and db.kv_get("setting:audio.volume") == 0.9
    db.close()


def test_profile_age_calculation():
    assert age_months_from_profile({"birth_month": "2025-12"}, dt.date(2026, 10, 20)) == 10
    assert age_months_from_profile({"age_months": "30", "birth_month": "2025-12"}) == 30
    assert age_months_from_profile({}) is None


def test_age_policy():
    infant = AgePolicy(10)
    assert infant.group == "infant"
    assert not infant.video_allowed() and infant.video_allowed(parent_override=True)
    # cloud AI: any age by default (the parent switches it on); a configured minimum still gates it
    assert infant.cloud_ai_allowed() and AgePolicy(None).cloud_ai_allowed()
    assert not AgePolicy(10, min_age_months_for_cloud_ai=24).cloud_ai_allowed()
    assert not AgePolicy(None, min_age_months_for_cloud_ai=24).cloud_ai_allowed()
    assert AgePolicy(30, min_age_months_for_cloud_ai=24).cloud_ai_allowed()
    assert AgePolicy(None).group == "unknown" and not AgePolicy(None).video_allowed()
    assert AgePolicy(40).cloud_ai_allowed() and AgePolicy(40).max_reply_words(30) == 30
    assert infant.max_reply_words(60) == 60 and infant.max_reply_words(1) == 3  # no age cap: a grown-up may ask
    assert age_group_for(20) == "toddler" and age_group_for(3) == "under_6_months"


def test_privacy_manager_events():
    ctx = make_test_context()
    seen = collect(ctx.bus, [Topics.PRIVACY_CHANGED])
    ctx.privacy.set(camera_enabled=False)
    assert seen and seen[-1].data["camera_enabled"] is False
    assert ctx.privacy.cloud_enabled is False


def test_privacy_cloud_refused_offline():
    ctx = make_test_context(mode="offline")
    with pytest.raises(PermissionError):
        ctx.privacy.set(cloud_enabled=True)


def test_kv_store_roundtrip():
    db = Database(":memory:")
    db.kv_set("a", {"x": [1, 2]})
    assert db.kv_get("a") == {"x": [1, 2]}
    assert db.kv_get("missing", 5) == 5
    with db.transaction():
        db.kv_set("b", 1)
    assert db.kv_items() == {"a": {"x": [1, 2]}, "b": 1}


def test_database_file_is_owner_only(tmp_path):
    import os
    import stat

    path = tmp_path / "x.db"
    path.write_bytes(b"")
    os.chmod(path, 0o644)
    db = Database(path)
    db.kv_set("a", 1)
    assert stat.S_IMODE(os.stat(path).st_mode) == 0o600
    db.close()
