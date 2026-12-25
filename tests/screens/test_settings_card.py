"""LittleBot's settings panel (a 3 s hold on the screen): the settings, what can open on the screen, the games,
the robot itself, arming the motors (on a second tap)."""

from __future__ import annotations

import asyncio
import itertools
import threading
import time

import pytest
from screens_helpers import FakeClock

from littlebot.core.runtime import AsyncRuntime
from littlebot.core.state import RobotState
from littlebot.games import art
from littlebot.games.catalog import GAMES
from littlebot.games.service import GamesService
from littlebot.screens import base, preview
from littlebot.screens.base import BODY_PX, PRESENTER_BOX, SMALL_PX, H, RecordingHost, W
from littlebot.screens.cards import settings as S
from littlebot.screens.service import ScreenService

pygame = pytest.importorskip("pygame")


async def make(ctx, **spec):
    card = await base.build({"card": "settings", **spec}, ctx, RecordingHost())
    assert isinstance(card, S.SettingsCard)
    return card


def press(card, cid):
    """Tap the middle of control ``cid`` (scrolled into the panel first, as a finger would)."""
    c = card.control(cid)
    assert c is not None, cid
    card.show_control(c)
    c = card.control(cid)
    assert S.VIEW.contains(c.rect) or not c.scrolls
    assert card.tap(*c.rect.center), cid
    return c


def wait_for(cond, seconds=2.0):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if cond():
            return True
        time.sleep(0.01)
    return cond()


class FakePower:
    def __init__(self, percent=64, charging=False, fitted=True):
        self.st = {"fitted": fitted, "connected": fitted, "percent": percent if fitted else None,
                   "charging": charging, "charged": False, "plugged_in": charging}

    def state(self):
        return dict(self.st)


class _Dash:
    urls = ("http://192.168.1.42:8765/", "http://littlebot.local:8765/", "http://127.0.0.1:8765/")
    port = 8765


class _Dashboard:
    dash = _Dash()


class _Robot:
    def __init__(self):
        self.dashboard = _Dashboard()
        self.slept: list[str] = []

    def sleep(self, source="parent"):
        self.slept.append(source)
        return True


class _Svc:
    """A feature's service as the panel uses it: ``check`` says why it can't open (an error code, else None),
    ``show`` / ``open`` open it, ``close`` / ``hang_up`` close it. Everything asked of it is kept in ``log``."""

    def __init__(self, code=None, fail=None):
        self.code, self.fail = code, fail
        self.active = False
        self.log: list[tuple] = []

    def check(self, *a, **kw):
        return self.code

    def unavailable_reason(self):
        return "not here" if self.code == "unavailable" else None

    async def _open(self, how, kw):
        self.log.append((how, kw))
        if self.fail:
            return {"ok": False, **self.fail}
        self.active = True
        return {"ok": True}

    async def show(self, camera=None, **kw):
        return await self._open("show", kw)

    async def open(self, **kw):
        return await self._open("open", kw)

    async def close(self, reason=""):
        self.log.append(("close", reason))
        self.active = False

    async def hang_up(self, reason=""):
        self.log.append(("hang_up", reason))
        self.active = False
        return {"ok": True, "was_call": False, "closed": True}


class _Mirror(_Svc):
    def __init__(self, code=None, phones=("the hall phone",), **kw):
        super().__init__(code, **kw)
        self.paired, self.kind, self.label = list(phones), None, ""

    def phones(self):
        return list(self.paired)

    def status(self):
        return {"kind": self.kind, "label": self.label, "state": "showing"}

    async def begin(self, kind, **kw):
        self.kind = kind
        return await self._open(f"begin {kind}", kw)

    async def astop(self, reason=""):
        self.log.append(("astop", reason))
        self.active = False


class _Capture(_Svc):
    """littlebot/capture: the gallery, a photo, a video, and the always-recording buffer."""

    def __init__(self, code=None, buffered=95.0, fail=None):
        super().__init__(code, fail=fail)
        self.recording = None
        self.buffered = buffered

    def status_buffer(self):
        return {"seconds": self.buffered, "running": True}

    async def _did(self, how, kw):
        self.log.append((how, kw))
        return {"ok": False, **self.fail} if self.fail else {"ok": True}

    async def show_gallery(self, **kw):
        return await self._did("show_gallery", kw)

    async def take_photo(self, **kw):
        return await self._did("take_photo", kw)

    async def start_video(self, **kw):
        res = await self._did("start_video", kw)
        if res["ok"]:
            self.recording = {"seconds": 0.0}
        return res

    async def stop_video(self, reason=""):
        self.log.append(("stop_video", reason))
        self.recording = None
        return {"ok": True}

    async def save_buffer(self, seconds=None, **kw):
        res = await self._did("save_buffer", kw)
        return {**res, "words": "Saved the last 3 minutes.", "seconds": 180.0} if res["ok"] else res


class _Screens:
    def __init__(self):
        self.shown: list[tuple] = []

    async def show(self, spec, **kw):
        self.shown.append((spec, kw))
        return {"ok": True}


class _Doorbell:
    def __init__(self, ctx, address=True, on=True):
        self.ctx, self.address, self.on = ctx, address, on
        self.changes: list[tuple] = []

    def available(self):
        return self.on

    def status(self):
        return {"has_address": self.address}

    def change(self, values, *, source="dashboard"):
        self.changes.append((values, source))
        self.ctx.settings.set("doorbell.enabled", values["enabled"], source=source)


class _Skills:
    def __init__(self, **skills):
        self.skills = skills

    def get(self, name):
        return self.skills.get(name)


class _FullDash(_Dash):
    def __init__(self):
        self.spawned: list[str] = []

    def spawn(self, coro, name=""):
        self.spawned.append(name)
        coro.close()


class _FullRobot(_Robot):
    """The robot's facade (littlebot/app/robot.py) as far as the panel asks it."""

    def __init__(self):
        super().__init__()
        self.dashboard = type("D", (), {"dash": _FullDash()})()
        self.did: list[tuple] = []

    async def stop_all(self, source="parent"):
        self.did.append(("stop_all", source))

    def request_shutdown(self, reason="", restart=False):
        self.did.append(("request_shutdown", reason, restart))

    def request_poweroff(self, reason=""):
        self.did.append(("request_poweroff", reason))


def full(ctx, monkeypatch):
    """A robot with everything fitted, switched on and set up: every row is there."""
    robot = ctx.extras["robot"] = _FullRobot()
    ctx.power = FakePower(64)
    ctx.wake, ctx.vision = object(), object()
    ctx.skills = _Skills(doorbell=_Doorbell(ctx))
    ctx.nanit, ctx.doorcam, ctx.calls, ctx.android = _Svc(), _Svc(), _Svc(), _Svc()
    ctx.capture, ctx.mirror, ctx.screens = _Capture(), _Mirror(), _Screens()
    ctx.config.motion.physical_enabled = True
    ctx.config.capture.buffer_enabled = True
    monkeypatch.setattr(S, "_runs_as_service", lambda: True)
    monkeypatch.setattr(S, "_poweroff_allowed", lambda ctx: True)
    return robot


async def settle(card, rid):
    """Let the robot's loop finish what row ``rid``'s button asked for."""
    for _ in range(50):
        await asyncio.sleep(0.01)
        card.update(0.05)
        if rid not in card.busy:
            break


ALL_ROWS = {
    "settings": ["vol", "bright", "dark", "flip", "cards", "sleep", "doze", "rest", "mic", "wake", "camera", "follow",
                 "lowbat", "door"],
    "apps": ["nanit", "doorcam", "gallery", "photo", "video", "always", "clip", "whatsapp", "iphone", "phone",
             "android", "glance"],
    "robot": ["stop", "motors", "dash", "battery", "software", "demo", "restart", "poweroff", "note"],
}


# ---------------------------------------------------------------- the card type
async def test_registered_as_an_internal_card_that_lingers_a_minute(ctx):
    assert "settings" in base.card_types()
    assert "settings" not in base.card_types(offered_only=True)  # never offered to the AI
    card = await make(ctx)
    assert card.tab == "settings" and card.linger_seconds == pytest.approx(60)
    assert card.status()["kind"] == "settings" and card.status()["tab"] == "settings"
    assert S.TABS == ("settings", "apps", "games", "robot")
    assert (await make(ctx, tab="apps")).tab == "apps" and (await make(ctx, tab="robot")).tab == "robot"
    assert (await make(ctx, tab="about")).tab == "robot"  # what the Robot tab was called
    assert (await make(ctx, tab="nonsense")).tab == "settings"


def test_steps_of_ten_percent():
    assert S.step_level(0.5, 1, 0, 0.8) == 0.6
    assert S.step_level(0.75, 1, 0, 0.8) == 0.8
    assert S.step_level(0.8, 1, 0, 0.8) == 0.8
    assert S.step_level(0.05, -1, 0, 0.8) == 0.0
    assert S.step_level(1.0, -1, 0.15, 1.0) == 0.9
    assert S.step_level(0.2, -1, 0.15, 1.0) == 0.15
    assert S.step_level(0.15, 1, 0.15, 1.0) == 0.2


# ---------------------------------------------------------------- the settings tab
async def test_volume_goes_through_the_speaker_and_stops_at_the_safe_maximum(ctx):
    ctx.audio.volume = 0.5
    card = await make(ctx)
    assert card.volume == 0.5 and card.max_volume == pytest.approx(0.8)
    press(card, "vol+")
    assert ctx.audio.volume == pytest.approx(0.6) and card.volume == pytest.approx(0.6)
    for _ in range(4):
        press(card, "vol+")
    assert ctx.audio.volume == pytest.approx(0.8) and card.volume == pytest.approx(0.8)  # never louder
    press(card, "vol-")
    assert ctx.audio.volume == pytest.approx(0.7)
    assert "click" in card.host.sounds and "boop" in card.host.sounds  # a click, and a boop at the end
    bar = card.control("vol:bar").rect
    card.tap(bar.x + bar.w * 0.21, bar.centery)  # a tap on the bar: that level (on the tens)
    assert ctx.audio.volume == pytest.approx(0.2)
    card.tap(bar.right - 2, bar.centery)
    assert ctx.audio.volume == pytest.approx(0.8)  # the far end is still the safe maximum
    card.update(1.0)  # (the speaker's volume isn't in the settings here: the card keeps what it set)
    assert card.volume == pytest.approx(0.8)


async def test_volume_without_a_speaker_sets_the_setting(ctx):
    ctx.audio = None
    card = await make(ctx)
    press(card, "vol+")
    assert ctx.settings.get("audio.volume") == pytest.approx(card.volume)


async def test_brightness_steps_down_to_the_floor_and_back(ctx):
    card = await make(ctx)
    assert card.brightness == 1.0
    press(card, "bright+")  # already the brightest
    assert ctx.settings.get("display.brightness") == 1.0
    for _ in range(12):
        press(card, "bright-")
    assert ctx.settings.get("display.brightness") == pytest.approx(0.15) and card.brightness == pytest.approx(0.15)
    press(card, "bright+")
    assert ctx.settings.get("display.brightness") == pytest.approx(0.2)


async def test_the_switches(ctx):
    card = await make(ctx)
    press(card, "dark")
    assert ctx.settings.get("display.theme") == "dark" and card.dark
    press(card, "dark")
    assert ctx.settings.get("display.theme") == "light" and not card.dark
    press(card, "flip")
    assert ctx.settings.get("display.flipped") is True and card.flipped
    press(card, "flip")
    assert ctx.settings.get("display.flipped") is False
    press(card, "cards")  # info cards off, and on again: at once
    assert ctx.settings.get("screens.enabled") is False and not card.cards_on
    press(card, "cards")
    assert ctx.settings.get("screens.enabled") is True and card.cards_on


async def test_the_panel_stays_and_opens_with_the_info_cards_off(ctx):
    screens = ctx.screens = ScreenService(ctx, clock=FakeClock())
    r = await screens.show({"card": "settings"}, source="touch")
    assert r["ok"] and screens.current.kind == "settings"
    ctx.settings.set("screens.enabled", False)  # switched off in the panel itself: the panel stays
    assert screens.active and screens.current.kind == "settings"
    screens.close("tap")
    assert (await screens.show({"card": "weather", "report": {}}, source="voice"))["error"] == "disabled"
    r = await screens.show({"card": "settings"}, source="touch")  # ...but the panel opens: it turns them on
    assert r["ok"] and screens.current.kind == "settings"
    screens.detach()


async def test_go_to_sleep_like_the_voice_tool(ctx):
    card = await make(ctx)
    press(card, "sleep")
    assert ctx.state.state == RobotState.SLEEPING
    card.update(0.1)
    assert card.sleeping and not card.notice
    robot = _Robot()
    ctx.extras["robot"] = robot
    ctx.state.transition(RobotState.IDLE, "test", force=True)
    card = await make(ctx)
    press(card, "sleep")
    assert robot.slept == ["screen"]  # robot.sleep, like RobotToolbox's go_to_sleep


async def test_a_change_made_elsewhere_shows_up(ctx):
    card = await make(ctx)
    ctx.settings.set("display.theme", "dark")  # the voice: "dark mode"
    ctx.settings.set("display.brightness", 0.4)  # an edge swipe
    ctx.settings.set("audio.volume", 0.3)  # the dashboard
    card.update(S.POLL_SECONDS + 0.01)
    assert card.dark and card.brightness == pytest.approx(0.4) and card.volume == pytest.approx(0.3)


async def test_a_change_that_fails_goes_back(ctx, monkeypatch):
    card = await make(ctx)

    def refuse(key, value, **kw):
        raise ValueError("no")

    monkeypatch.setattr(ctx.settings, "set", refuse)
    press(card, "flip")
    assert card.flipped  # at once on the screen...
    card.update(S.POLL_SECONDS + 0.01)
    assert not card.flipped  # ...and back when the robot refused it


def test_changes_run_on_the_robots_loop_not_the_display_thread(ctx):
    rt = AsyncRuntime("settings-card-test")
    rt.start()
    ctx.runtime = rt
    try:
        threads: list[str] = []
        real = ctx.settings.set
        gate = threading.Event()

        def slow_set(key, value, **kw):
            threads.append(threading.current_thread().name)
            gate.wait(2)  # SQLite being slow
            return real(key, value, **kw)

        ctx.settings.set = slow_set
        card = asyncio.run(make(ctx))
        t0 = time.monotonic()
        press(card, "dark")
        press(card, "bright-")
        press(card, "bright-")
        assert time.monotonic() - t0 < 0.5  # the taps never waited for it
        assert card.dark and card.brightness == pytest.approx(0.8)
        card.update(S.POLL_SECONDS + 0.01)
        assert card.dark and card.brightness == pytest.approx(0.8)  # nothing flips back while it is on its way
        gate.set()
        assert wait_for(lambda: ctx.settings.get("display.theme") == "dark"
                        and ctx.settings.get("display.brightness") == pytest.approx(0.8))
        assert threads and threading.main_thread().name not in threads
        assert len(threads) <= 3  # the theme, and the brightness: only its newest value after the one under way
    finally:
        rt.stop()


# ---------------------------------------------------------------- the games tab
async def test_games_tab_shows_every_game_and_a_tap_starts_it(ctx):
    clock = FakeClock()
    ctx.games = GamesService(ctx, seed=1)
    ctx.screens = ScreenService(ctx, clock=clock)
    try:
        r = await ctx.screens.show({"card": "settings", "tab": "games"}, source="touch")
        assert r["ok"]
        card = ctx.screens.current
        assert [g.id for g in card.games] == [g.id for g in GAMES]
        assert "Bubble Pop" in card.describe() and "Rock Paper Scissors" in card.describe()
        assert all(card.control(f"game:{g.id}").rect.h >= 90 for g in GAMES)
        c = card.control("game:colours")
        x, y = c.rect.center
        ctx.screens.handle_press(x / W, y / H)
        ctx.screens.handle_release(x / W, y / H)
        assert card.starting == "colours"
        for _ in range(100):
            await asyncio.sleep(0.01)
            if ctx.games.active:
                break
        assert ctx.games.active and ctx.games.status()["id"] == "colours"
        assert ctx.games.status()["source"] == "screen"
        assert not ctx.screens.active  # the game took the screen
    finally:
        ctx.screens.detach()
        ctx.games.close()


async def test_a_game_that_cannot_start_says_why(ctx):
    card = await make(ctx, tab="games")
    card.link.start_game = lambda gid, done: done(False, "LittleBot's screen is busy right now.")
    press(card, "game:memory")
    card.update(0.1)
    assert card.starting is None and "busy" in card.notice and "uhoh" in card.host.sounds
    card.link.start_game = None
    card.notice = ""
    press(card, "game:rps")
    assert "can't start here" in card.notice


async def test_games_scroll_by_drag_and_spring_back(ctx):
    card = await make(ctx, tab="games")
    assert card.max_offset > 0
    card.drag(0, -100)
    assert card.offset == pytest.approx(100) and card.animating
    card.drag_end()
    for _ in range(90):
        card.update(1 / 30)
    assert 0 < card.offset <= card.max_offset
    card.drag(0, 3000)
    card.drag_end()
    card.velocity = 0
    for _ in range(60):
        card.update(1 / 30)
    assert card.offset == 0.0
    assert card.offsets["settings"] == 0.0  # each tab keeps its own place


# ---------------------------------------------------------------- the robot tab: about LittleBot
async def test_about_shows_the_dashboard_and_the_battery(ctx):
    ctx.extras["robot"] = _Robot()
    ctx.power = FakePower(64, charging=True)
    card = await make(ctx, tab="robot")
    assert card.urls == ["192.168.1.42:8765", "littlebot.local:8765"] and not card.local_only
    assert card.battery == {"percent": 64, "charging": True, "full": False, "plugged_in": True,
                            "weak_charger": False, "minutes_left": None}
    assert card._row_words("battery") == ("Battery", "Charging")
    card.battery = {**card.battery, "charging": False, "plugged_in": False, "weak_charger": True}
    assert card._row_words("battery") == ("Battery", "Goes down: the charger is too weak")
    card.battery = {**card.battery, "charging": True, "plugged_in": True, "weak_charger": False}
    d = card.describe()
    assert "192.168.1.42:8765" in d and "64%" in d and "charging" in d
    ctx.power.st["percent"] = 63
    card.update(S.POLL_SECONDS + 0.01)
    assert card.battery["percent"] == 63  # kept up to date while it shows


async def test_about_without_a_battery_or_a_running_dashboard(ctx):
    ctx.power = FakePower(fitted=False)
    card = await make(ctx, tab="robot")
    assert card.battery is None and "battery" not in card.describe().lower()
    assert "battery" not in card.row_ids() and "lowbat" not in card.row_ids("settings")
    assert len(card.urls) == 1 and card.urls[0].endswith(f".local:{ctx.config.dashboard.port}")
    ctx.power = None
    assert (await make(ctx, tab="robot")).battery is None


async def test_about_says_when_only_the_robot_can_open_the_dashboard(ctx):
    robot = _Robot()
    robot.dashboard.dash = type("D", (), {"urls": ["http://127.0.0.1:8765/"], "port": 8765})()
    ctx.extras["robot"] = robot
    card = await make(ctx, tab="robot")
    assert card.urls == ["127.0.0.1:8765"] and card.local_only


async def test_about_says_the_version_how_long_it_is_on_and_the_time_left(ctx):
    import littlebot

    ctx.power = FakePower(40)
    ctx.power.st["time_left_minutes"] = 135
    card = await make(ctx, tab="robot")
    name, words = card._row_words("software")
    assert name == f"LittleBot {littlebot.__version__}" and words.startswith("On for ")
    assert card._row_words("battery") == ("Battery", "About 2 hours left")
    assert S.ago(30) == "less than a minute" and S.ago(60) == "1 minute" and S.ago(2 * 86400) == "2 days"
    assert card.row_ids()[-1] == "note" and "3 seconds" in " ".join(card._note_layout()[0])


# ---------------------------------------------------------------- the voice, keys, layout
async def test_describe_and_status_for_the_voice(ctx):
    ctx.audio.volume = 0.4
    ctx.settings.set("display.theme", "dark")
    card = await make(ctx)
    d = card.describe()
    assert d.startswith("LittleBot's settings: volume 40%") and "dark mode on" in d
    assert "brightness 100%" in d and "info cards during chats on" in d and "right way up" in d
    st = card.status()
    assert st["volume"] == 0.4 and st["dark"] is True and st["brightness"] == 1.0 and st["cards"] is True
    assert card.command("tab", {"name": "games"}) and card.tab == "games"
    assert card.command("tab", {"name": "apps"}) and card.tab == "apps"
    assert card.command("tab", {"name": "about"}) and card.tab == "robot"
    assert card.command("tab", {"name": "nope"}) is False and card.command("dance", {}) is False


async def test_tabs_and_close(ctx):
    card = await make(ctx)
    press(card, "tab:games")
    assert card.tab == "games" and card.host.sounds[-1] == "pop"
    press(card, "tab:apps")
    assert card.tab == "apps"
    press(card, "tab:robot")
    assert card.tab == "robot" and card.control("tab:about") is None
    press(card, "close")
    assert card.host.closed


async def test_arrow_keys_move_a_highlight_and_enter_presses(ctx):
    ctx.audio.volume = 0.5
    card = await make(ctx)
    assert card.focus == "tab:settings"
    assert card.key("down") and card.focus == "tab:apps" and card.keyboard
    assert card.key("up") and card.focus == "tab:settings"
    assert card.key("up") and card.focus == "close"
    assert card.key("down") and card.focus == "vol+"
    assert card.key("left") and card.focus == "vol-"
    assert card.key("return")
    assert ctx.audio.volume == pytest.approx(0.4)
    assert card.key("down") and card.focus == "bright-"
    for want in ("dark", "flip", "cards", "sleep"):
        assert card.key("down") and card.focus == want
    assert S.VIEW.contains(card.control("sleep").rect)  # scrolled to it
    assert card.key("left") and card.focus.startswith("tab:")
    card.focus = "flip"
    assert card.key("space") and ctx.settings.get("display.flipped") is True
    card.focus = "tab:games"
    assert card.key("enter") and card.tab == "games"
    assert card.key("right") and card.focus.startswith("game:")
    assert card.key("q") is False


async def test_every_target_is_big_on_the_screen_and_clear_of_the_eyes(ctx, monkeypatch):
    full(ctx, monkeypatch)  # every row there is
    card = await make(ctx)
    px, py, pw, ph = PRESENTER_BOX
    eyes = pygame.Rect(px, py, pw, ph).inflate(2 * S.EYES_MARGIN, 2 * S.EYES_MARGIN)
    canvas = pygame.Rect(0, 0, W, H)
    for tab in S.TABS:
        card.open_tab(tab)
        card.offset = 0
        assert card.row_ids() == ALL_ROWS.get(tab, [])
        for c in card.controls():
            card.show_control(card.control(c.id))  # (where it is now: the list scrolled meanwhile)
            r = card.control(c.id).rect
            assert r.h >= 90 and r.w >= 90, c.id
            assert canvas.contains(r), c.id
            assert not r.colliderect(eyes), c.id
            if c.scrolls:
                assert S.VIEW.contains(r), c.id
        card.offset = 0
        shown = [c.rect for c in card.controls() if not c.scrolls or S.VIEW.contains(c.rect)]
        for i, a in enumerate(shown):
            for b in shown[i + 1:]:
                assert not a.colliderect(b), (a, b)
    assert not S.PANEL.colliderect(eyes) and not S.CLOSE.colliderect(eyes)
    assert S.BODY_PX == BODY_PX and SMALL_PX >= 28


async def test_taps_outside_the_panel_never_reach_rows_scrolled_out_of_it(ctx):
    card = await make(ctx)
    card.offset = card.max_offset
    vol = card.control("vol+").rect
    assert vol.bottom < S.VIEW.top  # scrolled up out of the panel
    assert card.control_at(vol.centerx, vol.centery) is None


async def test_draws_in_both_themes(ctx, tmp_path, monkeypatch):
    full(ctx, monkeypatch)
    ctx.power = FakePower(12)
    ctx.nanit.active, ctx.android.code, ctx.calls.code = True, "not_set_up", "disabled"  # on, and two greyed rows
    try:
        corners = {}
        for dark in (False, True):
            art.set_dark(dark)
            for tab in S.TABS:
                card = await make(ctx, tab=tab)
                card.keyboard = True
                if tab == "games":
                    card.focus, card.starting = "game:star", "star"
                    card.say_notice("Busy")
                if tab == "robot":
                    card.press("restart")  # asking for the second tap
                    card.say_notice("Words long enough for two lines in the panel. Words long enough for them.")
                out = preview.render(card, tmp_path / f"{tab}_{'dark' if dark else 'light'}.png", seconds=0.4)
                img = pygame.image.load(str(out))
                assert img.get_size() == (W, H)
                corners[(dark, tab)] = img.get_at((W - 4, H - 4))
            for tab in ("settings", "apps", "robot"):
                card = await make(ctx, tab=tab)
                card.offset = card.max_offset
                card.sleeping = True
                preview.render(card, tmp_path / f"scrolled_{tab}_{dark}.png", seconds=0.2)
        ctx.nanit = ctx.doorcam = ctx.calls = ctx.android = ctx.capture = ctx.mirror = ctx.screens = None
        card = await make(ctx, tab="apps")  # nothing to open on this robot: it says so
        assert card.row_ids() == [] and card.max_offset == 0
        preview.render(card, tmp_path / "empty.png", seconds=0.2)
        light, dark_px = corners[(False, "settings")], corners[(True, "settings")]
        assert sum(dark_px[:3]) < sum(light[:3]) - 200  # the night background
    finally:
        art.set_dark(False)


# ---------------------------------------------------------------- with the screen service
async def test_opened_by_touch_closes_on_close_esc_the_eyes_and_after_a_minute(ctx):
    clock = FakeClock()
    ctx.screens = ScreenService(ctx, clock=clock)
    try:
        r = await ctx.screens.show({"card": "settings"}, source="touch")
        assert r["ok"] and r["showing"].startswith("LittleBot's settings:")
        card = ctx.screens.current
        x, y = S.CLOSE.center
        ctx.screens.handle_press(x / W, y / H)
        ctx.screens.handle_release(x / W, y / H)
        ctx.screens.tick()  # (a card's own close is picked up by the next check)
        assert not ctx.screens.active and ctx.screens.status()["last"]["reason"] == "closed by the card"
        await ctx.screens.show({"card": "settings"}, source="touch")
        assert ctx.screens.handle_key("escape") and not ctx.screens.active
        await ctx.screens.show({"card": "settings"}, source="touch")
        bx, by, bw, bh = ctx.screens.current.presenter_box
        ctx.screens.handle_press((bx + bw / 2) / W, (by + bh / 2) / H)  # the eyes
        assert not ctx.screens.active
        await ctx.screens.show({"card": "settings"}, source="touch")
        card = ctx.screens.current
        clock.advance(50)
        ctx.screens.tick()
        x, y = card.control("dark").rect.center
        ctx.screens.handle_press(x / W, y / H)  # a touch starts the minute again
        ctx.screens.handle_release(x / W, y / H)
        assert card.dark
        clock.advance(55)
        ctx.screens.tick()
        assert ctx.screens.active
        clock.advance(6)
        ctx.screens.tick()
        assert not ctx.screens.active
    finally:
        ctx.screens.detach()


async def test_drag_through_the_service_scrolls_the_rows_without_pressing_them(ctx):
    ctx.screens = ScreenService(ctx, clock=FakeClock())
    try:
        await ctx.screens.show({"card": "settings"}, source="touch")
        card = ctx.screens.current
        x, y = card.control("flip").rect.center
        ctx.screens.handle_press(x / W, y / H)
        ctx.screens.handle_drag(x / W, (y - 60) / H)
        ctx.screens.handle_drag(x / W, (y - 150) / H)
        ctx.screens.handle_release(x / W, (y - 150) / H)
        assert card.offset > 100 and not card.flipped and ctx.settings.get("display.flipped") is False
    finally:
        ctx.screens.detach()


# ---------------------------------------------------------------- which rows a robot has
async def test_a_bare_robot_only_has_the_rows_it_can_use(ctx):
    card = await make(ctx)  # the simulator: no battery, wake word, camera, doorbell, real motors, services
    assert card.row_ids("settings") == ["vol", "bright", "dark", "flip", "cards", "sleep", "doze", "rest", "mic"]
    assert card.row_ids("apps") == []
    assert card.row_ids("robot") == ["stop", "dash", "software", "note"]
    heads = [rid for rid, kind, _y, _h in card.plan("settings") if kind == "head"]
    assert heads == ["head:Sound and screen", "head:Resting", "head:Listening and looking"]  # no empty group


async def test_a_full_robot_has_every_row_under_its_heading(ctx, monkeypatch):
    full(ctx, monkeypatch)
    card = await make(ctx)
    for tab, rows in ALL_ROWS.items():
        assert card.row_ids(tab) == rows
        plan = card.plan(tab)
        assert plan[0][1] == "head" and all(a[2] + a[3] == b[2] for a, b in itertools.pairwise(plan))
        assert card.content_height(tab) == plan[-1][2] + plan[-1][3] + S.ROW_PAD
    heads = [rid[5:] for tab in ("settings", "apps", "robot") for rid, kind, _y, _h in card.plan(tab) if kind == "head"]
    assert heads == ["Sound and screen", "Resting", "Listening and looking", "Alerts", "Cameras",
                     "Photos and videos", "Calls and phones", "More", "Now", "About LittleBot", "Care"]
    assert set(S._ICONS) >= {rid for rows in ALL_ROWS.values() for rid in rows} - {"dash", "battery", "note"}


async def test_every_rows_words_fit_beside_its_control(ctx, monkeypatch):
    from littlebot.screens.cards import _kit

    full(ctx, monkeypatch)
    card = await make(ctx)

    def fits(tab, rid, kind):
        r = card.row_rect(rid, tab)
        ctl = card.control(f"{rid}-") or card.control(rid)
        right = r.right - S.SWITCH_W if kind == "switch" else ctl.rect.x
        room = right - 14 - (r.x + 74)
        name, sub = card._row_words(rid)
        assert _kit.ellipsize(name, BODY_PX, room) == name, (rid, name)
        assert _kit.ellipsize(sub, SMALL_PX, room) == sub, (rid, sub)
        word = card._button_words(rid)[0] if kind == "button" else ""
        assert art.font(BODY_PX).size(word)[0] <= ctl.rect.w - 24, (rid, word)

    def every_row():
        for tab in ("settings", "apps", "robot"):
            card.open_tab(tab)
            for rid, kind, _y, _h in card.plan(tab):
                if kind in ("level", "switch", "button"):
                    fits(tab, rid, kind)

    every_row()  # as they are
    for svc in (ctx.nanit, ctx.doorcam, ctx.calls, ctx.android, ctx.mirror, ctx.capture):
        svc.active = True
    ctx.capture.recording = {"seconds": 3.0}
    ctx.settings.set(S.ARMED, True)
    for key in (S.MIC, S.CAMERA, S.WAKE, S.FOLLOW, S.CARDS):
        ctx.settings.set(key, False)
    ctx.settings.set(S.REST_AFTER, 0)
    card.update(S.POLL_SECONDS + 0.01)
    every_row()  # everything on the screen, the switches off
    for svc in (ctx.nanit, ctx.doorcam, ctx.calls, ctx.android, ctx.mirror, ctx.capture):
        svc.active = False
    ctx.capture.recording = None
    for code in ("disabled", "not_set_up", "not_installed", "mirror_off", "not_paired", "cloud_off",
                 "microphone_off", "camera_off", "no_camera", "in_call", "disk_full", "no_encoder", "no_player"):
        for svc in (ctx.nanit, ctx.doorcam, ctx.calls, ctx.android, ctx.mirror, ctx.capture):
            svc.code = code
        ctx.capture.buffered = 0.0
        card.update(S.POLL_SECONDS + 0.01)
        every_row()  # greyed, saying what it needs
    for rid in S.CONFIRM:  # asking for the second tap
        on_robot = rid in S.ACTIONS or rid == "motors"
        card.open_tab("robot" if on_robot else "settings")
        card.confirm = (rid, card.t + 1)
        fits(card.tab, rid, "button" if on_robot else "switch")
    ctx.settings.set(S.ARMED, False)
    card.update(S.POLL_SECONDS + 0.01)
    card.open_tab("robot")
    card.confirm = ("motors", card.t + 1)
    fits("robot", "motors", "button")  # "Yes, arm"


# ---------------------------------------------------------------- the settings tab: resting, listening, alerts
async def test_doze_and_rest_in_the_dark(ctx):
    card = await make(ctx)
    assert card.switch_on("doze") and card._row_words("rest")[0] == "Rest in the dark"
    press(card, "doze")
    assert ctx.settings.get("face.doze_enabled") is False and not card.switch_on("doze")
    seen = []
    for _ in range(4):
        press(card, "rest")
        seen.append((ctx.settings.get("face.screen_off_after_seconds"), card._button_words("rest")[0]))
    assert seen == [(600, "10 min"), (1800, "30 min"), (0, "Never"), (180, "3 min")]
    assert S.next_rest(45) == 180 and S.next_rest("nonsense") == 600 and S.rest_name(0) == "Never"
    ctx.face = None  # no face to rest: no rows for it
    assert not {"doze", "rest"} & set((await make(ctx)).row_ids())


@pytest.mark.parametrize(("row", "key", "flag"), [("mic", "privacy.microphone_enabled", "microphone_enabled"),
                                                  ("camera", "privacy.camera_enabled", "camera_enabled")])
async def test_the_microphone_and_the_camera_go_off_at_once_and_on_with_a_second_tap(ctx, row, key, flag):
    ctx.vision = object()
    card = await make(ctx)
    press(card, row)  # off: at once, through the Privacy switches (what the dashboard does)
    assert ctx.settings.get(key) is False and getattr(ctx.privacy, flag) is False and not card.switch_on(row)
    press(card, row)  # on: it asks first
    assert ctx.settings.get(key) is False and card.status()["confirm"] == row
    assert card._row_words(row)[1] == S.CONFIRM[row] and "again" in S.CONFIRM[row]
    card.update(S.CONFIRM_SECONDS + 0.1)  # nobody tapped again: the question goes
    assert card.confirm is None and ctx.settings.get(key) is False
    press(card, row)
    press(card, "doze")  # a tap elsewhere: the question is off too
    assert card.confirm is None
    press(card, row)
    press(card, row)  # the second tap
    assert ctx.settings.get(key) is True and getattr(ctx.privacy, flag) is True and card.switch_on(row)


async def test_the_wake_word_and_follow_faces(ctx):
    assert "wake" not in (await make(ctx)).row_ids() and "follow" not in (await make(ctx)).row_ids()
    ctx.wake, ctx.vision = object(), object()
    card = await make(ctx)
    assert card._row_words("wake") == ('"Hey LittleBot"', "Wakes it for a chat")
    press(card, "wake")
    assert ctx.settings.get("wake.enabled") is False
    press(card, "follow")
    assert ctx.settings.get("vision.follow_faces") is False
    assert "clear_gaze" in [c[0] for c in ctx.face.calls]  # as the dashboard's switch: the eyes let go
    press(card, "follow")
    assert ctx.settings.get("vision.follow_faces") is True
    press(card, "mic")
    assert card._row_words("wake")[1] == "Needs the microphone"
    press(card, "camera")
    assert card._row_words("follow")[1] == "Needs the camera"


async def test_battery_warnings_and_door_alerts(ctx):
    assert not {"lowbat", "door"} & set((await make(ctx)).row_ids())
    ctx.power = FakePower(80)
    bell = _Doorbell(ctx)
    ctx.skills = _Skills(doorbell=bell)
    card = await make(ctx)
    press(card, "lowbat")
    assert ctx.settings.get("power.announce_low") is False
    press(card, "door")  # through the doorbell skill, like the dashboard's switch
    assert bell.changes == [({"enabled": False}, "screen")] and ctx.settings.get("doorbell.enabled") is False
    assert not card.switch_on("door")
    bell.address = False  # no address set up yet: alerts can't arrive, no row
    assert "door" not in (await make(ctx)).row_ids()
    ctx.skills = _Skills()
    assert "door" not in (await make(ctx)).row_ids()


# ---------------------------------------------------------------- the apps tab
OPENS = [  # (row, the service on ctx, how the panel opens it, how it closes it)
    ("nanit", "nanit", ("show", {"source": "screen"}), ("close", S.CLOSED)),
    ("doorcam", "doorcam", ("show", {"source": "screen"}), ("close", S.CLOSED)),
    ("whatsapp", "calls", ("open", {"source": "screen"}), ("hang_up", S.CLOSED)),
    ("android", "android", ("open", {"source": "screen"}), ("close", S.CLOSED)),
]


@pytest.mark.parametrize(("row", "attr", "opens", "closes"), OPENS)
async def test_an_app_row_opens_it_and_closes_it_while_it_is_on(ctx, row, attr, opens, closes):
    assert row not in (await make(ctx, tab="apps")).row_ids()  # no such service: no row
    svc = _Svc("unavailable")
    setattr(ctx, attr, svc)
    assert row not in (await make(ctx, tab="apps")).row_ids()  # not on this robot (its config): no row
    svc.code = None
    card = await make(ctx, tab="apps")
    assert card.row_ids() == [row] and card.status()["apps"] == {row: "ready"}
    c = card.control(row)
    assert c.rect.w >= S.BUTTON and c.rect.h >= S.BUTTON and card._button_words(row)[0] == S.APP_BUTTONS[row][0]
    press(card, row)
    assert row in card.busy and card._button_words(row)[0] == "Wait"
    press(card, row)  # a second tap meanwhile does nothing
    await settle(card, row)
    assert svc.log == [opens] and row in card.active and not card.notice  # the feature's own call, from "screen"
    assert card._button_words(row)[0] == "Close" and card._row_words(row)[1] == "On the screen now"
    press(card, row)  # tapped while it is on: it closes
    await settle(card, row)
    assert svc.log[-1] == closes and row not in card.active
    card.draw(pygame.Surface((W, H)))


@pytest.mark.parametrize(("row", "attr", "code", "words"), [
    ("nanit", "nanit", "disabled", S.SWITCHED_OFF), ("nanit", "nanit", "not_set_up", S.NOT_SET_UP),
    ("nanit", "nanit", "no_player", S.NOT_SET_UP),
    ("doorcam", "doorcam", "disabled", S.SWITCHED_OFF), ("doorcam", "doorcam", "not_installed", S.NOT_SET_UP),
    ("whatsapp", "calls", "disabled", S.SWITCHED_OFF), ("whatsapp", "calls", "microphone_off", "Needs the microphone"),
    ("android", "android", "disabled", S.SWITCHED_OFF), ("android", "android", "not_set_up", S.NOT_SET_UP),
])
async def test_an_app_that_is_switched_off_or_not_set_up_is_greyed_and_only_says_so(ctx, row, attr, code, words):
    svc = _Svc(code)
    setattr(ctx, attr, svc)
    card = await make(ctx, tab="apps")
    assert card.row_ids() == [row] and card.status()["apps"] == {row: "off"}
    assert card._row_words(row)[1] == words and card._button_words(row)[2] is True  # greyed
    press(card, row)
    await asyncio.sleep(0.02)
    card.update(0.05)
    assert svc.log == [] and row not in card.busy  # nothing is asked of the feature
    assert card.notice == words + "." and "boop" in card.host.sounds
    card.draw(pygame.Surface((W, H)))
    svc.code = None  # switched on / set up on the dashboard meanwhile: the row follows
    card.update(S.POLL_SECONDS + 0.01)
    assert card.status()["apps"] == {row: "ready"} and card._button_words(row)[2] is False


async def test_the_apps_are_not_greyed_while_littlebot_sleeps(ctx):
    """They wake it (the real views' own check, nothing set up here but the state)."""
    from littlebot.core.state import RobotState
    from littlebot.mirror.service import MirrorService

    ctx.mirror = MirrorService(ctx, which=lambda n: f"/usr/bin/{n}", screen=True)
    ctx.state.transition(RobotState.SLEEPING, "idle timeout")
    assert S.RobotLink(ctx).features()["iphone"] == S.READY


async def test_an_app_that_cannot_open_says_why_in_few_words(ctx):
    ctx.nanit = _Svc(fail={"error": "not_ready", "detail": "LittleBot has an error right now. Switch it off and on."})
    ctx.calls = _Svc(fail={"error": "low_memory",
                           "detail": "There isn't enough free memory for WhatsApp right now. Close something."})
    ctx.android = _Svc(fail={"error": ""})
    card = await make(ctx, tab="apps")
    press(card, "nanit")
    await settle(card, "nanit")
    assert card.notice == "LittleBot has an error right now."  # its first sentence
    assert "uhoh" in card.host.sounds and "nanit" not in card.active
    press(card, "whatsapp")
    await settle(card, "whatsapp")
    assert card.notice == "There isn't enough free memory for WhatsApp right now."  # its first sentence
    press(card, "android")
    await settle(card, "android")
    assert card.notice == "That didn't work."
    assert S.screen_words({"error": "who_knows", "detail": "x" * 300}) == "x" * S.NOTICE_CHARS


async def test_the_door_camera_takes_the_screen_as_a_source():
    from littlebot.doorcam.service import SOURCES

    assert S.SOURCE == "screen" and "screen" in SOURCES  # (else the door camera would log it as the voice)


async def test_the_door_camera_says_what_it_needs(ctx):
    ctx.doorcam = _Svc("not_paired")
    card = await make(ctx, tab="apps")
    assert card._row_words("doorcam") == ("Door camera", "No phone is paired yet")
    ctx.doorcam.code = "mirror_off"
    card.update(S.POLL_SECONDS + 0.01)
    assert card._row_words("doorcam")[1] == "Needs phone mirroring switched on"


async def test_showing_a_phone(ctx):
    mirror = ctx.mirror = _Mirror()
    card = await make(ctx, tab="apps")
    assert card.row_ids() == ["iphone", "phone"]
    press(card, "iphone")
    await settle(card, "iphone")
    assert mirror.log == [("begin iphone", {"source": "screen"})] and card.active == {"iphone"}
    assert "Screen Mirroring" in card.notice and ctx.config.mirror.airplay_name in card.notice  # what to do next
    assert card._button_words("iphone")[0] == "Stop" and card._button_words("phone")[0] == "Start"
    press(card, "iphone")
    await settle(card, "iphone")
    assert mirror.log[-1] == ("astop", S.CLOSED) and not card.active
    press(card, "phone")
    await settle(card, "phone")
    assert mirror.log[-1] == ("begin android", {"source": "screen"}) and card.active == {"phone"}
    mirror.label = "door camera"  # a session another feature started (the door camera): not this row's to stop
    card.update(S.POLL_SECONDS + 0.01)
    assert not card.active
    mirror.active, mirror.paired = False, []
    card.update(S.POLL_SECONDS + 0.01)
    assert card._row_words("phone")[1] == "No phone is paired yet" and card._button_words("phone")[2]
    mirror.code = "not_installed"
    card.update(S.POLL_SECONDS + 0.01)
    assert card._row_words("iphone")[1] == S.NOT_SET_UP and card._row_words("phone")[1] == S.NOT_SET_UP


async def test_the_gallery_a_photo_and_a_video(ctx):
    cap = ctx.capture = _Capture()
    assert (await make(ctx, tab="apps")).row_ids() == ["gallery", "photo", "video"]  # (no always-recording buffer)
    ctx.config.capture.buffer_enabled = True
    card = await make(ctx, tab="apps")
    assert card.row_ids() == ["gallery", "photo", "video", "always", "clip"]
    for row, call in (("gallery", "show_gallery"), ("photo", "take_photo"), ("video", "start_video")):
        press(card, row)
        await settle(card, row)
        assert cap.log[-1] == (call, {"source": "screen"})  # the capture service's own calls
    assert card.active == {"video"} and card._button_words("video")[0] == "Stop"
    assert card._row_words("video")[1] == "Recording now" and "Stop" in card.notice
    press(card, "video")
    await settle(card, "video")
    assert cap.log[-1][0] == "stop_video" and not card.active and "gallery" in card.notice
    cap.code = "camera_off"  # the camera switched off in Privacy: no photo, no video, the gallery still opens
    card.update(S.POLL_SECONDS + 0.01)
    assert card.status()["apps"]["photo"] == "off" and card._row_words("video")[1] == "The camera is switched off"
    assert card.status()["apps"]["gallery"] == "ready"
    n = len(cap.log)
    press(card, "photo")
    assert len(cap.log) == n and card.notice == "The camera is switched off."
    cap.code = "unavailable"
    assert (await make(ctx, tab="apps")).row_ids() == []


async def test_always_recording_goes_round_auto_on_off(ctx):
    ctx.capture = _Capture()
    ctx.config.capture.buffer_enabled = True
    card = await make(ctx, tab="apps")
    assert card.always == "auto" and card.status()["always_recording"] == "auto"
    press(card, "always")
    assert ctx.settings.get("capture.always_recording") == "on" and card.always == "on"
    press(card, "always")
    assert ctx.settings.get("capture.always_recording") == "off"
    press(card, "always")
    assert ctx.settings.get("capture.always_recording") == "auto" and "click" in card.host.sounds
    ctx.settings.set("capture.always_recording", "on")  # changed elsewhere (the voice; a low battery puts it back)
    card.update(S.POLL_SECONDS + 0.1)
    assert card.always == "on" and card._row_words("always") == ("Always recording", "On the battery too")
    ctx.config.capture.buffer_enabled = False  # switched off in the config: no rows for it
    assert (await make(ctx, tab="apps")).row_ids() == ["gallery", "photo", "video"]


async def test_save_the_last_minutes_from_the_panel(ctx):
    assert "clip" not in (await make(ctx, tab="apps")).row_ids()  # no capture service: no row
    ctx.config.capture.buffer_enabled = True
    ctx.capture = _Capture()
    card = await make(ctx, tab="apps")
    assert card._row_words("clip") == ("Save the last 3 minutes", "As a video in the gallery")
    press(card, "clip")
    assert card.saving
    await settle(card, "clip")
    assert ctx.capture.log == [("save_buffer", {"source": "screen", "announce": True})]  # LittleBot says it itself
    assert card.notice == "Saved the last 3 minutes." and not card.saving
    ctx.capture = _Capture(fail={"error": "nothing_buffered",
                                 "detail": "There's nothing to save. Always recording is off."})
    card = await make(ctx, tab="apps")
    press(card, "clip")
    await settle(card, "clip")
    assert card.notice == "There's nothing to save." and "uhoh" in card.host.sounds
    ctx.capture = _Capture(buffered=0.0)  # nothing recorded: the button could only fail, so it is greyed
    card = await make(ctx, tab="apps")
    assert card._row_words("clip")[1] == "Nothing is recorded yet" and card._button_words("clip")[2]
    press(card, "clip")
    assert ctx.capture.log == [] and card.notice == "Nothing is recorded yet."


async def test_the_whatsapp_row_is_a_button_like_the_others(ctx):
    ctx.calls = _Svc()
    card = await make(ctx, tab="apps")
    assert card._row_words("whatsapp") == ("WhatsApp", "Video calls: call or answer")
    press(card, "whatsapp")
    assert card.calling
    await settle(card, "whatsapp")
    assert card.whatsapp_on and not card.calling
    ctx.calls.code = "cloud_off"
    card.update(S.POLL_SECONDS + 0.01)
    assert card._row_words("whatsapp")[1] == "On the screen now"  # still on: it can be closed
    press(card, "whatsapp")
    await settle(card, "whatsapp")
    assert not card.whatsapp_on and card._row_words("whatsapp")[1] == "Needs the internet (Privacy)"


async def test_today_is_the_glance_card_of_the_double_tap(ctx):
    screens = ctx.screens = _Screens()
    card = await make(ctx, tab="apps")
    assert card.row_ids() == ["glance"]
    press(card, "glance")
    await settle(card, "glance")
    assert screens.shown == [({"card": "glance"}, {"source": "touch"})]
    press(card, "tab:settings")
    press(card, "cards")  # info cards off: the glance card wouldn't open
    press(card, "tab:apps")
    assert card._row_words("glance")[1] == "Info cards are switched off"
    press(card, "glance")
    assert len(screens.shown) == 1


async def test_the_panel_opens_a_camera_through_the_screen_service_and_the_robots_loop(ctx):
    rt = AsyncRuntime("settings-card-apps")
    rt.start()
    ctx.runtime = rt
    ctx.nanit = _Svc()
    try:
        card = await make(ctx, tab="apps")
        t0 = time.monotonic()
        press(card, "nanit")
        assert time.monotonic() - t0 < 0.5
        assert wait_for(lambda: ctx.nanit.log == [("show", {"source": "screen"})])
        card.update(0.05)
        assert wait_for(lambda: card.update(0.05) or "nanit" not in card.busy)
    finally:
        rt.stop()


# ---------------------------------------------------------------- the robot tab: stop, motors, care
async def test_stop_everything(ctx):
    from littlebot.core.events import Topics

    stops = []
    ctx.bus.subscribe(Topics.STOP_ALL, lambda e: stops.append(dict(e.data)))
    card = await make(ctx, tab="robot")
    assert card._row_words("stop") == ("Stop everything", "Talking, music, games, moving")
    press(card, "stop")  # no robot facade (a bare context): what the big STOP publishes
    await settle(card, "stop")
    assert stops == [{"source": "screen"}] and card.notice == "Everything is stopped."
    robot = ctx.extras["robot"] = _FullRobot()
    ctx.nanit = _Svc()
    ctx.nanit.active = True
    card = await make(ctx, tab="robot")
    card.update(S.POLL_SECONDS + 0.01)
    assert card._row_words("stop")[1] == "Now: the baby camera"  # what is going on
    press(card, "stop")
    await settle(card, "stop")
    assert robot.did == [("stop_all", "screen")] and len(stops) == 1  # the robot's own stop_all


async def test_motors_arm_on_a_second_tap_and_disarm_on_one(ctx, caplog):
    from littlebot.motion.controller import ARMED_KEY

    assert S.ARMED == ARMED_KEY
    assert "motors" not in (await make(ctx, tab="robot")).row_ids()  # simulated motors: nothing real to arm
    ctx.config.motion.physical_enabled = True
    card = await make(ctx, tab="robot")
    assert card._row_words("motors") == ("Motors", "Off: the head and arms keep still")
    assert card._button_words("motors")[:3] == ("Arm", "", False)
    press(card, "motors")  # the first tap only asks
    assert ctx.settings.get(ARMED_KEY) is False
    assert card._row_words("motors")[1] == S.CONFIRM["motors"] and card._button_words("motors")[0] == "Yes, arm"
    with caplog.at_level("WARNING", logger="littlebot.screens.settings"):
        press(card, "motors")  # the second tap arms
        await asyncio.sleep(0.05)
    assert ctx.settings.get(ARMED_KEY) is True and card.armed
    assert "physical motion ARMED from the settings on the screen" in caplog.text
    assert card._button_words("motors")[0] == "Disarm" and "Armed" in card._row_words("motors")[1]
    press(card, "motors")  # one tap, no question: off is the safe way
    await asyncio.sleep(0.05)
    assert ctx.settings.get(ARMED_KEY) is False and not card.armed


async def test_arming_waits_for_its_second_tap_only_a_while(ctx):
    from littlebot.motion.controller import ARMED_KEY

    ctx.config.motion.physical_enabled = True
    card = await make(ctx, tab="robot")
    press(card, "motors")
    card.update(S.CONFIRM_SECONDS + 0.1)  # too late: the question is gone
    press(card, "motors")  # ... so this one asks again
    await asyncio.sleep(0.05)
    assert ctx.settings.get(ARMED_KEY) is False
    press(card, "motors")
    await asyncio.sleep(0.05)
    assert ctx.settings.get(ARMED_KEY) is True


async def test_no_arming_during_an_emergency_stop_or_without_real_motors(ctx):
    from littlebot.motion.controller import ARMED_KEY

    ctx.config.motion.physical_enabled = True
    card = await make(ctx, tab="robot")
    ctx.motion.estop = True
    press(card, "motors")
    press(card, "motors")
    await asyncio.sleep(0.05)
    assert ctx.settings.get(ARMED_KEY) is False and "emergency stop" in card.notice
    assert card.confirm is None
    with pytest.raises(PermissionError):  # asked directly, the link checks too
        card.link._setter(S.ARMED)(True)
    ctx.motion.estop = False
    ctx.config.motion.physical_enabled = False
    with pytest.raises(PermissionError):
        card.link._setter(S.ARMED)(True)
    assert ctx.settings.get(ARMED_KEY) is False


async def test_only_the_motors_row_arms_the_motors(ctx, monkeypatch):
    from littlebot.motion.controller import ARMED_KEY

    robot = full(ctx, monkeypatch)
    card = await make(ctx)
    for _round in range(2):  # (twice: every question gets its second tap)
        for tab in ("settings", "apps", "robot"):
            card.open_tab(tab)
            for c in list(card.controls()):
                if c.id in ("close", "motors") or c.id.startswith("tab:") or c.id.endswith(":bar"):
                    continue
                card.press(c.id)
                card.press(c.id)
                await asyncio.sleep(0)
                assert ctx.settings.get(ARMED_KEY) is False, c.id
    for _ in range(20):
        await asyncio.sleep(0.01)
        card.update(0.05)
    assert ctx.settings.get(ARMED_KEY) is False
    assert ("request_shutdown", "restart from the settings on the screen", True) in robot.did  # (they did act)


async def test_test_the_screen_runs_the_dashboards_face_demo(ctx, monkeypatch):
    assert "demo" not in (await make(ctx, tab="robot")).row_ids()  # no running dashboard to run it
    robot = full(ctx, monkeypatch)
    card = await make(ctx, tab="robot")
    press(card, "demo")
    await settle(card, "demo")
    assert robot.dashboard.dash.spawned == ["face_demo"] and card.host.closed  # the face shows it


@pytest.mark.parametrize(("row", "first", "asked", "did"), [
    ("restart", "Restart", "Yes, restart", ("request_shutdown", "restart from the settings on the screen", True)),
    ("poweroff", "Switch off", "Yes, off", ("request_poweroff", "switched off in the settings on the screen")),
])
async def test_restart_and_switch_off_ask_for_a_second_tap(ctx, monkeypatch, row, first, asked, did):
    robot = full(ctx, monkeypatch)
    card = await make(ctx, tab="robot")
    assert card._button_words(row)[0] == first
    press(card, row)  # the first tap only asks
    await asyncio.sleep(0.02)
    assert robot.did == [] and card.status()["confirm"] == row and row not in card.busy
    assert card._row_words(row)[1] == S.CONFIRM[row] and card._button_words(row)[0] == asked
    assert "LittleBot" in S.CONFIRM[row] and "again" in S.CONFIRM[row]  # clearly worded
    card.update(S.CONFIRM_SECONDS + 0.1)  # too late: it has to be asked again
    assert card.confirm is None and card._button_words(row)[0] == first
    press(card, row)
    assert robot.did == []
    card.drag(0, -30)  # a drag (a child's hand sliding over it) takes the question away too
    card.drag_end()
    assert card.confirm is None
    press(card, row)
    press(card, "stop")  # ... and so does a tap on something else
    await settle(card, "stop")
    assert card.confirm is None and did not in robot.did
    press(card, row)
    press(card, row)  # the second tap, in time
    for _ in range(20):
        await asyncio.sleep(0.01)
        card.update(0.05)
    assert robot.did[-1] == did and row in card.busy  # on its way: the button stays put until LittleBot is gone
    assert card.notice and card._button_words(row)[2] is True
    press(card, row)
    await asyncio.sleep(0.02)
    assert robot.did.count(did) == 1


async def test_restart_and_switch_off_are_only_there_when_they_can_work(ctx, monkeypatch):
    robot = full(ctx, monkeypatch)
    assert {"restart", "poweroff"} <= set((await make(ctx, tab="robot")).row_ids())
    monkeypatch.setattr(S, "_poweroff_allowed", lambda ctx: False)  # power.allow_poweroff (not a Raspberry Pi)
    assert "poweroff" not in (await make(ctx, tab="robot")).row_ids()
    assert "restart" in (await make(ctx, tab="robot")).row_ids()
    monkeypatch.setattr(S, "_poweroff_allowed", lambda ctx: True)
    monkeypatch.setattr(S, "_runs_as_service", lambda: False)  # started by hand: nothing would start it again,
    assert not {"restart", "poweroff"} & set((await make(ctx, tab="robot")).row_ids())  # and no power-off is allowed
    monkeypatch.undo()
    assert S._poweroff_allowed(ctx) is False  # the test robot is a simulation
    ctx.config.power.allow_poweroff = True
    assert S._poweroff_allowed(ctx) is True
    del robot.dashboard
    ctx.extras["robot"] = _Robot()  # a facade that can't power off or restart
    assert not {"restart", "poweroff", "demo"} & set((await make(ctx, tab="robot")).row_ids())


def test_running_as_a_service_is_read_from_the_cgroup(monkeypatch, tmp_path):
    import builtins

    real = builtins.open

    def fake(text):
        f = tmp_path / "cgroup"
        f.write_text(text)
        monkeypatch.setattr(builtins, "open", lambda path, *a, **kw: real(f if path == "/proc/self/cgroup" else path,
                                                                           *a, **kw))

    fake("0::/user.slice/user-1000.slice/user@1000.service/app.slice/littlebot.service\n")
    assert S._runs_as_service() is True
    fake("0::/user.slice/user-1000.slice/session-3.scope\n")
    assert S._runs_as_service() is False


# ---------------------------------------------------------------- nothing private, nothing that can only fail
async def test_nothing_private_or_dangerous_is_on_the_panel(ctx, monkeypatch):
    full(ctx, monkeypatch)
    card = await make(ctx)
    ids = {rid for rows in ALL_ROWS.values() for rid in rows}
    assert ids == {rid for tab in ("settings", "apps", "robot") for rid in card.row_ids(tab)}
    words = " ".join(" ".join(card._row_words(rid)) for rid in ids if rid not in ("dash", "note")).lower()
    for never in ("delete", "sign in", "sign out", "password", "token", "key", "contact", "number", "browser",
                  "lights", "reset"):
        assert never not in words, never
    assert S.SOURCE == "screen" and not {"browser", "smart", "contacts", "arm"} & ids
    assert set(S.CONFIRM) == {"restart", "poweroff", "mic", "camera", "motors"}
