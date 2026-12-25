"""The parent dashboard's JavaScript in headless Chromium, against the REAL robot.

The robot is built through the composition root (every real subsystem, mock devices) and serves
the dashboard on an ephemeral port, as in ``test_integration_dashboard.py``; a phone- or
desktop-sized browser then clicks through pages like a parent. These are regression tests for
UI behaviour that API tests cannot see. External requests (YouTube thumbnails) are blocked.

Skipped when Playwright or a Chromium build is not available.
"""

from __future__ import annotations

import glob
import os
import re
from typing import Any

import pytest

pytest.importorskip("playwright.sync_api")

from playwright.sync_api import Error as PlaywrightError  # noqa: E402
from playwright.sync_api import expect, sync_playwright  # noqa: E402

from littlebot.app.robot import LittleBot  # noqa: E402
from littlebot.chatgpt.auth import ChatGPTAuth  # noqa: E402
from littlebot.core.context import build_core_context  # noqa: E402
from littlebot.hardware.system import MockSystemMonitor  # noqa: E402
from littlebot.testing import make_test_config  # noqa: E402

pytestmark = pytest.mark.slow

PASSWORD = "a-good-parent-password"
PHONE = {"width": 390, "height": 844}
DESKTOP = {"width": 1280, "height": 800}


def _chromium_candidates() -> list[str | None]:
    out: list[str | None] = [os.environ.get("LITTLEBOT_TEST_CHROMIUM") or None]
    roots = [os.environ.get("PLAYWRIGHT_BROWSERS_PATH", ""), "/opt/pw-browsers", os.path.expanduser("~/.cache/ms-playwright")]
    for root in filter(None, roots):
        out += sorted(glob.glob(os.path.join(root, "chromium-*", "chrome-linux*", "chrome")), reverse=True)
        out += sorted(glob.glob(os.path.join(root, "chromium_headless_shell-*", "chrome-*", "*headless_shell")), reverse=True)
    return out


@pytest.fixture(scope="module")
def browser():
    pw = sync_playwright().start()
    launched, errors = None, []
    for exe in [None] + [c for c in _chromium_candidates() if c]:
        try:
            launched = pw.chromium.launch(executable_path=exe) if exe else pw.chromium.launch()
            break
        except PlaywrightError as e:
            errors.append(str(e).splitlines()[0])
    if launched is None:
        pw.stop()
        pytest.skip(f"no Chromium available for Playwright: {errors[:2]}")
    yield launched
    launched.close()
    pw.stop()


@pytest.fixture(scope="module")
def robot(browser, tmp_path_factory):
    cfg = make_test_config(dashboard={"enabled": True, "port": 0})
    ctx = build_core_context(cfg, db_path=":memory:", monitor=MockSystemMonitor())
    ctx.clock.scale = 1.0  # activities run in real time, like for a parent
    ctx.extras["chatgpt_auth"] = ChatGPTAuth(tmp_path_factory.mktemp("chatgpt") / "chatgpt_auth.json")  # never a real sign-in
    bot = LittleBot(ctx)
    bot.build_subsystems()
    bot.start()
    base = f"http://127.0.0.1:{bot.dashboard.port}"
    # First-run setup once; every test's browser reuses the session cookie.
    setup = browser.new_context()
    r = setup.request.post(f"{base}/api/setup", data={"setup_code": bot.dashboard.auth.issue_setup_code(),
                                                       "password": PASSWORD})
    assert r.ok, r.text()
    state = setup.storage_state()
    setup.close()
    yield bot, base, state
    bot.shutdown("test end")


class Parent:
    """One browser (phone or desktop) logged in to the dashboard; collects JS errors."""

    def __init__(self, browser: Any, robot: Any, viewport: dict[str, int], scheme: str = "light") -> None:
        self.bot, self.base, state = robot
        mobile = viewport == PHONE
        self.context = browser.new_context(viewport=viewport, storage_state=state, is_mobile=mobile, has_touch=mobile,
                                           color_scheme=scheme)
        self.context.route(re.compile(r"^(?!http://127\.0\.0\.1[:/])"), lambda route: route.abort())
        self.page = self.context.new_page()
        self.errors: list[str] = []
        self.page.on("pageerror", lambda e: self.errors.append(str(e)))
        self.page.on("console", lambda m: self.errors.append(m.text) if m.type == "error" and "status of" not in m.text else None)

    def open(self, page_id: str) -> Any:
        self.page.goto(f"{self.base}/#/{page_id}")
        expect(self.page.locator(".topbar")).to_be_visible()
        return self.page

    def api(self, method: str, path: str, body: Any = None) -> Any:
        """Same-origin API call from inside the page (session cookie + CSRF token)."""
        return self.page.evaluate(
            """async ([method, path, body]) => {
                 const r = await fetch('/api' + path, {method, credentials: 'same-origin', headers: {
                   'Content-Type': 'application/json', 'X-CSRF-Token': window.littlebot.session.csrf_token},
                   body: method === 'GET' ? undefined : JSON.stringify(body || {})});
                 return r.json(); }""", [method, path, body])

    def close(self) -> None:
        self.context.close()


@pytest.fixture
def phone(browser, robot):
    p = Parent(browser, robot, PHONE)
    yield p
    p.api("POST", "/stop")  # leave the shared robot idle for the next test
    assert p.errors == []
    p.close()


@pytest.fixture
def desktop(browser, robot):
    p = Parent(browser, robot, DESKTOP)
    yield p
    assert p.errors == []
    p.close()


def test_starting_an_activity_on_a_phone_brings_its_running_card_into_view(phone):
    page = phone.open("activities")
    phone.api("PUT", "/profile", {"age_months": None, "birth_month": ""})
    page.reload()
    expect(page.locator("article.act").first).to_be_visible()
    card = page.locator("article.act").last  # far down the list on a phone
    card.scroll_into_view_if_needed()
    card.get_by_role("button", name="Start").click()
    running = page.locator(".act-running")
    expect(running).to_be_visible()
    expect(running).to_be_in_viewport()  # with its Pause / Stop and caregiver answer buttons
    expect(running.get_by_role("button", name="Stop")).to_be_visible()


def test_suggested_activities_section(phone):
    page = phone.open("activities")
    phone.api("PUT", "/profile", {"nickname": "Sami", "age_months": 10})
    phone.api("PUT", "/activities/again_again/preferences", {"favourite": True})
    page.reload()
    section = page.get_by_role("region", name="Suggested activities")
    expect(section.get_by_role("heading", name="Suggested for Sami")).to_be_visible()
    expect(section).to_contain_text("Picked for 10 months")
    items = section.locator(".suggest-item")
    expect(items).to_have_count(6)
    expect(items.first).to_contain_text("Again! Again!")  # favourite first
    # Disallowing an activity in the list below removes it from the suggestions.
    card = page.locator("article.act", has=page.get_by_role("heading", name="Again! Again!", exact=True))
    card.get_by_role("checkbox").uncheck()
    expect(items.first).not_to_contain_text("Again! Again!")
    card.get_by_role("checkbox").check()
    expect(items.first).to_contain_text("Again! Again!")
    # Start straight from a suggestion.
    items.first.get_by_role("button").click()
    expect(page.locator(".act-running")).to_contain_text("Again! Again!")
    phone.api("POST", "/stop")
    # Without a nickname or age.
    phone.api("PUT", "/profile", {"nickname": "", "age_months": None, "birth_month": ""})
    phone.api("PUT", "/activities/again_again/preferences", {"favourite": False})
    page.reload()
    expect(section.get_by_role("heading", name="Suggested for your child")).to_be_visible()
    expect(section).to_contain_text("Add your child's age")


def test_running_activity_without_step_text_never_shows_null(desktop):
    """Right after Start (and in steps without words) the engine reports step_text "" - the cards
    must simply leave that line out, not print "null"."""
    import json

    def blank_step(route):
        resp = route.fetch()
        st = resp.json()
        if st.get("activities", {}).get("running"):
            st["activities"].update(step_text="", total_steps=0, prompt=None)
        route.fulfill(response=resp, body=json.dumps(st))

    page = desktop.open("home")
    page.route("**/api/status", blank_step)
    desktop.api("POST", "/activities/peekaboo/start")
    home_card = page.locator("section.card", has=page.get_by_role("heading", name="Activity"))
    expect(home_card).to_contain_text("Playing")
    assert "null" not in home_card.inner_text()
    page.get_by_role("link", name="Activities").first.click()
    running = page.locator(".act-running")
    expect(running).to_contain_text("Now playing")
    assert "null" not in running.inner_text()
    assert "null" not in page.locator("article.act").first.inner_text()
    desktop.api("POST", "/stop")


def test_devices_page_shows_the_mock_camera_as_simulated(desktop):
    page = desktop.open("devices")
    camera = page.locator("section.card", has=page.get_by_role("heading", name="Camera"))
    expect(camera.locator(".card-head .badge")).to_have_text("Simulated")  # not "Working"


def test_turning_videos_off_shows_why_they_will_not_play(desktop):
    page = desktop.open("media")
    switch = page.locator(".switch-row", has_text="Videos allowed")
    expect(switch.locator("input")).to_be_checked()
    switch.locator(".switch").click()
    expect(page.locator(".banner", has_text="Videos are turned off")).to_be_visible()
    switch.locator(".switch").click()
    expect(page.locator(".banner", has_text="Videos are turned off")).to_have_count(0)
    assert desktop.bot.ctx.settings.get("media.enabled") is True


def test_a_video_paused_for_a_chat_shows_on_home_and_videos_and_resumes(desktop):
    bot = desktop.bot
    media, settings = bot.ctx.media, bot.ctx.settings
    profile = settings.get("profile")
    settings.set("profile", {**(profile or {}), "age_months": 30})
    item = media.add_item("https://www.youtube.com/watch?v=dQw4w9WgXcQ", "Bus Song")
    try:
        bot.runtime.run(media.play(item["id"]))
        assert bot.runtime.run(media.hold("wake word", wait=0.0))  # "Hey LittleBot" while it played
        page = desktop.open("home")
        expect(page.get_by_text(re.compile(r"Paused at 0:00 for a chat\. It stops in [12] min"))).to_be_visible()
        page = desktop.open("media")
        held = page.locator(".now-playing").get_by_text(re.compile("Paused at 0:00 for a chat"))
        expect(held).to_be_visible()
        page.locator(".now-playing").get_by_role("button", name="Resume").click()
        expect(held).to_be_hidden()
        assert media.status()["state"] == "loading" and media.status()["held"] is None
    finally:
        bot.runtime.run(media.stop())
        media.remove_item(item["id"])
        settings.set("profile", profile)
    # the approved item's YouTube thumbnail is blocked on purpose (no external requests in these tests)
    desktop.errors[:] = [e for e in desktop.errors if e != "Failed to load resource: net::ERR_FAILED"]


def test_assistant_page_offers_chatgpt_sign_in_and_live_voice(phone):
    page = phone.open("assistant")
    expect(page.get_by_role("heading", name="ChatGPT account")).to_be_visible()
    expect(page.get_by_role("button", name="Sign in with ChatGPT")).to_be_visible()
    expect(page.get_by_role("heading", name="Live voice (GPT-Live)")).to_be_visible()
    expect(page.get_by_text("I am with my child and will stay for the whole conversation.")).to_be_visible()
    # Cloud off (the default): starting is refused with a plain explanation, and nothing is started.
    page.get_by_label("I am with my child and will stay for the whole conversation.").check()
    page.get_by_role("button", name="Start live voice").click()
    expect(page.get_by_text("Cloud communication is turned off in Privacy.").first).to_be_visible()
    assert phone.api("GET", "/chatgpt")["live"]["active"] is False
    if os.environ.get("LITTLEBOT_AI_SCREENSHOT"):  # for eyeballing the layout
        page.screenshot(path=os.environ["LITTLEBOT_AI_SCREENSHOT"], full_page=True)
    expect(page.get_by_role("heading", name="What the AI may know")).to_be_visible()
    assert page.locator("#ai-provider").count() == 0  # the old voice's provider picker is gone


def test_ask_what_littlebot_sees_card_and_privacy_switch(phone):
    page = phone.open("assistant")
    card = page.locator("section.card", has=page.get_by_role("heading", name="Ask what LittleBot sees"))
    card.scroll_into_view_if_needed()
    expect(card).to_be_visible()
    expect(card.get_by_label("Your question")).to_have_attribute("placeholder", "How many fingers am I holding up?")
    expect(card.get_by_label("Say the answer out loud")).not_to_be_checked()
    expect(card.get_by_text("Photos sent today: 0")).to_be_visible()
    expect(card.locator(".banner", has_text="Can’t look right now")).to_be_visible()  # off by default
    # Pressing the button anyway explains why, and no photo is taken.
    card.get_by_label("Your question").fill("How many fingers am I holding up?")
    card.get_by_role("button", name="Look and answer").click()
    expect(card.locator(".banner", has_text="No answer")).to_be_visible()
    expect(card.get_by_text("Photos sent today: 0")).to_be_visible()
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")  # no sideways scroll
    page = phone.open("privacy")
    row = page.locator(".switch-row", has_text="Let the AI look through the camera when asked")
    expect(row).to_be_visible()
    expect(row.get_by_role("switch")).not_to_be_checked()  # off by default


def test_whos_who_shows_the_live_camera_to_line_people_up(phone):
    page = phone.open("profile")
    card = page.locator("section.card", has=page.get_by_role("heading", name="Who's who"))
    card.scroll_into_view_if_needed()
    vision = phone.bot.ctx.vision
    assert vision.status()["live_view"]["viewers"] == 0  # not until asked
    streams = []
    page.on("request", lambda r: streams.append(r.url) if "/api/camera/stream" in r.url else None)
    card.get_by_role("button", name="Show camera").click()
    expect(card.locator(".cam-fps")).to_have_text(re.compile(r"^\d+\.\d fps$"))
    expect(card.get_by_role("button", name="Hide camera")).to_be_visible()
    assert vision.status()["live_view"]["viewers"] == 1 and streams  # the same stream as the Camera page
    painted = page.evaluate("""() => {
        const c = document.querySelector('section.card .cam-canvas');
        const d = c.getContext('2d').getImageData(0, 0, c.width, c.height).data;
        let sum = 0; for (let i = 0; i < d.length; i += 397) sum += d[i];
        return [c.width, sum]; }""")
    assert painted[0] > 0 and painted[1] > 0
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")  # no sideways scroll
    card.get_by_role("button", name="Hide camera").click()
    expect(card.get_by_role("button", name="Show camera")).to_be_visible()
    assert _wait(lambda: vision.status()["live_view"]["viewers"] == 0, timeout=2.0)
    card.get_by_role("button", name="Show camera").click()  # and leaving the page stops it at once
    expect(card.locator(".cam-fps")).to_have_text(re.compile(r"^\d+\.\d fps$"))
    page.goto(f"{phone.base}/#/home")
    expect(page.get_by_role("heading", name="Devices & privacy")).to_be_visible()
    assert _wait(lambda: vision.status()["live_view"]["viewers"] == 0, timeout=2.0)


def test_whom_littlebot_listens_to_and_correcting_a_name(phone):
    """Somebody LittleBot met by itself may be called something else than it understood."""
    from littlebot.vision.faces import PeopleStore

    phone.open("home")
    kim = PeopleStore(phone.bot.ctx.db).add_person("Kym", met=True)
    page = phone.open("profile")
    card = page.locator("section.card", has=page.get_by_role("heading", name="Who's who"))
    listen, ask = card.get_by_label("Who LittleBot listens to in a conversation"), card.get_by_role("switch")
    try:
        expect(listen).to_have_value("starter")
        expect(ask).to_be_checked()
        expect(card.get_by_text('only picks up the voice that said "Hey LittleBot"', exact=False)).to_be_visible()
        ask.uncheck(force=True)
        expect(page.get_by_text("LittleBot won't ask new people for their name.")).to_be_visible()
        listen.select_option("anyone")
        expect(card.get_by_text("Everything that is said in the room counts", exact=False)).to_be_visible()
        expect(ask).to_be_disabled()  # (nobody is told apart then)
        assert (v := phone.api("GET", "/people")["voices"])["listen_to"] == "anyone" and v["ask_names"] is False
        met = card.get_by_text("LittleBot met Kym in a conversation on", exact=False)
        expect(met).to_contain_text("Is this a child? Then tick the box:")
        card.get_by_role("button", name="Change Kym's name").click()
        page.get_by_role("dialog").get_by_label("Name").fill("Kim")
        page.get_by_role("dialog").get_by_role("button", name="Save").click()
        expect(card.get_by_role("button", name="Remove Kim")).to_be_visible()
        expect(card.get_by_text("in a conversation on", exact=False)).to_have_count(0)  # (a grown-up has looked)
        assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")  # no sideways scroll
        card.get_by_role("button", name="Remove Kim").click()
        expect(page.get_by_role("dialog")).to_contain_text("and what it remembers about them")
        page.get_by_role("dialog").get_by_role("button", name="Cancel").click()
    finally:  # leave the shared robot as it was
        phone.api("DELETE", f"/people/{kim['id']}")
        phone.api("PUT", "/people/settings", {"listen_to": "starter", "ask_names": True})


def test_whos_who_on_the_profile_page_and_its_privacy_switch(phone):
    page = phone.open("profile")
    card = page.locator("section.card", has=page.get_by_role("heading", name="Who's who"))
    card.scroll_into_view_if_needed()
    expect(card.locator(".banner", has_text="Recognising family members is off")).to_be_visible()  # off by default
    expect(card.get_by_text("Nobody added yet.")).to_be_visible()
    expect(card.get_by_text("Never the photos.", exact=False)).to_be_visible()
    card.get_by_label("Name", exact=True).fill("Ali")
    card.get_by_label("Who they are").fill("dad")
    card.get_by_role("button", name="Add person").click()
    expect(card.get_by_text("Ali (dad)")).to_be_visible()
    expect(card.get_by_role("button", name="Take a sample")).to_be_visible()
    expect(card.locator(".banner", has_text="Recognising family voices is off")).to_be_visible()  # off by default
    expect(card.get_by_text("Voice: not set up.")).to_be_visible()
    expect(card.get_by_role("button", name="Record Ali's voice")).to_be_visible()
    expect(card.get_by_role("button", name="Forget Ali's voice")).to_be_hidden()  # nothing to forget
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")  # no sideways scroll
    (ali,) = phone.api("GET", "/people")["people"]
    assert ali["name"] == "Ali" and ali["samples"] == 0 and ali["voice_samples"] == 0
    phone.api("DELETE", f"/people/{ali['id']}")  # leave the shared robot as it was
    page = phone.open("privacy")
    row = page.locator(".switch-row", has_text="Recognise family members")
    expect(row).to_be_visible()
    expect(row.get_by_role("switch")).not_to_be_checked()
    row = page.locator(".switch-row", has_text="Recognise family voices")
    expect(row).to_be_visible()
    expect(row.get_by_role("switch")).not_to_be_checked()  # off by default


def test_settings_show_where_the_weather_is_for_and_let_the_parent_change_it(phone):
    page = phone.open("settings")
    card = page.locator("section.card", has=page.get_by_role("heading", name="Weather & time"))
    card.scroll_into_view_if_needed()
    # Cloud off (the default): nothing is looked up, and the card says why there's no weather.
    expect(card.get_by_text("Weather location: not known yet (from your internet connection, approximate)")).to_be_visible()
    expect(card.locator(".banner", has_text="Cloud communication is off in Privacy.")).to_be_visible()
    expect(card.get_by_text("Automatic (°")).to_be_visible()
    card.get_by_role("button", name="Change").click()
    card.get_by_label("Place").fill("43.65, -79.38")  # coordinates need no place search
    card.get_by_label("Units").select_option("celsius")
    card.get_by_role("button", name="Save").click()
    expect(card.get_by_text("Weather location: 43.65, -79.38 (set on the dashboard)")).to_be_visible()
    expect(card.get_by_role("button", name="Change")).to_be_visible()
    assert phone.bot.ctx.settings.get("info.location")["latitude"] == 43.65
    assert phone.bot.ctx.settings.get("info.units") == "celsius"
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")  # no sideways scroll
    # A name needs the place search, so with cloud off the parent is told what to do.
    card.get_by_role("button", name="Change").click()
    card.get_by_label("Place").fill("Toronto")
    card.get_by_role("button", name="Save").click()
    expect(page.get_by_text("Turn on cloud communication in Privacy first").first).to_be_visible()
    card.get_by_role("button", name="Use my internet connection").click()
    expect(card.get_by_text("Weather location: not known yet (from your internet connection, approximate)")).to_be_visible()
    card.get_by_role("button", name="Change").click()
    card.get_by_label("Units").select_option("auto")
    card.get_by_role("button", name="Use my internet connection").click()
    expect(card.get_by_role("button", name="Change")).to_be_visible()
    assert phone.bot.ctx.settings.get("info.location") == {} and phone.bot.ctx.settings.get("info.units") == "auto"


def _wait(pred: Any, timeout: float = 5.0) -> bool:
    import time

    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if pred():
            return True
        time.sleep(0.05)
    return pred()


def test_camera_live_view_on_a_phone(phone):
    page = phone.open("more")
    page.get_by_role("link", name="Camera & drive").click()  # on a phone: More -> Camera & drive
    expect(page.get_by_role("heading", name="Live view")).to_be_visible()
    stage = page.locator(".cam-stage")
    expect(stage.get_by_text("Press “Start live view” to see what LittleBot sees.")).to_be_visible()
    vision = phone.bot.ctx.vision
    assert vision.status()["live_view"]["viewers"] == 0  # nothing until the parent presses Start
    stream_requests, frame_requests = [], []
    page.on("request", lambda r: stream_requests.append(r.url) if "/api/camera/stream" in r.url
            else frame_requests.append(r.url) if "/api/camera/frame" in r.url else None)
    page.get_by_role("button", name="Start live view").click()
    expect(page.locator(".cam-live")).to_be_visible()
    expect(page.locator(".cam-fps")).to_have_text(re.compile(r"^\d+\.\d fps$"))
    assert vision.status()["live_view"]["viewers"] == 1
    painted = page.evaluate("""() => {
        const c = document.querySelector('.cam-canvas');
        const d = c.getContext('2d').getImageData(0, 0, c.width, c.height).data;
        let sum = 0; for (let i = 0; i < d.length; i += 397) sum += d[i];
        return [c.width, c.height, sum]; }""")
    cc = phone.bot.ctx.config.camera  # the mock camera's picture, in the configured shape (16:9 for 1080p)
    assert 0 < painted[0] <= 480 and painted[0] * cc.capture_height == painted[1] * cc.capture_width and painted[2] > 0
    assert stream_requests and not frame_requests  # one stream, not one request per frame
    expect(page.get_by_text(re.compile(r"^1 device \(this one\)$"))).to_be_visible()
    with page.expect_download() as download:
        page.get_by_role("button", name="Take snapshot").click()
    assert re.fullmatch(r"littlebot-\d{8}-\d{6}\.jpg", download.value.suggested_filename)
    page.get_by_role("button", name="Stop live view").click()
    expect(page.get_by_role("button", name="Start live view")).to_be_visible()
    assert _wait(lambda: vision.status()["live_view"]["viewers"] == 0)
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")  # no sideways scroll


def test_camera_view_stops_when_the_parent_leaves_the_page(phone):
    page = phone.open("camera")
    page.get_by_role("button", name="Start live view").click()
    expect(page.locator(".cam-live")).to_be_visible()
    vision = phone.bot.ctx.vision
    assert vision.status()["live_view"]["viewers"] == 1
    page.goto(f"{phone.base}/#/home")
    expect(page.get_by_role("heading", name="Devices & privacy")).to_be_visible()
    assert _wait(lambda: vision.status()["live_view"]["viewers"] == 0, timeout=2.0)  # told at once, not after the idle time


def test_camera_view_explains_privacy_off_and_video_pause(desktop):
    from littlebot.core.state import RobotState

    page = desktop.open("camera")
    stage = page.locator(".cam-stage")
    bot = desktop.bot
    try:
        page.get_by_role("button", name="Start live view").click()
        expect(page.locator(".cam-live")).to_be_visible()
        assert bot.ctx.state.transition(RobotState.PLAYING_MEDIA, "test video")
        expect(stage.get_by_text("Paused while a video plays on LittleBot")).to_be_visible(timeout=5000)
        bot.ctx.state.release(RobotState.PLAYING_MEDIA)
        expect(page.locator(".cam-live")).to_be_visible(timeout=8000)  # comes back by itself
        desktop.api("PUT", "/privacy", {"camera_enabled": False})
        expect(stage.get_by_text("Camera is off (Privacy)")).to_be_visible(timeout=5000)
        expect(page.locator(".cam-live")).to_be_hidden()
        expect(page.get_by_role("button", name="Start live view")).to_be_disabled()
        assert bot.ctx.vision.status()["live_view"]["viewers"] == 0
    finally:
        desktop.api("PUT", "/privacy", {"camera_enabled": True})
        if bot.ctx.state.state == RobotState.PLAYING_MEDIA:
            bot.ctx.state.release(RobotState.PLAYING_MEDIA)
    expect(page.get_by_role("button", name="Start live view")).to_be_enabled(timeout=5000)
def test_activity_voices_card_records_in_the_chatgpt_voice_with_the_parents_ok_for_the_name(phone, tmp_path):
    import sys
    from pathlib import Path

    sys.path.insert(0, str(Path(__file__).resolve().parent / "chatgpt"))
    from chatgpt_helpers import signed_in_auth

    ctx = phone.bot.ctx
    page = phone.open("activities")
    phone.api("PUT", "/profile", {"nickname": "Amara", "age_months": 10})
    ctx.settings.set("ai.share_child_name", False)  # on by default
    page.reload()
    card = page.get_by_role("region", name="Activity voices")
    expect(card).to_contain_text("lines LittleBot says in activities, games and chats are recorded in its ChatGPT voice")
    expect(card.locator(".banner")).to_contain_text("Turn on cloud communication in Privacy first")  # not yet
    signed_out = ctx.extras["chatgpt_auth"]
    ctx.extras["chatgpt_auth"] = signed_in_auth(tmp_path)  # (a stand-in sign-in: nothing is recorded here)
    phone.api("PUT", "/privacy", {"cloud_enabled": True})
    try:
        page.reload()
        expect(card.get_by_role("button", name="Record activity voices in the ChatGPT voice")).to_be_visible()
        box = card.get_by_role("checkbox", name=re.compile("Also record the .* lines with Amara's name"))
        expect(box).not_to_be_checked()  # the name is only sent to ChatGPT with the parent's OK
        count = card.get_by_text(re.compile(r"^\d+ lines to record"))
        without = count.inner_text()
        box.check()
        expect(count).not_to_have_text(without)
        expect(card).to_contain_text("The activities for Amara's age come first")
        assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")  # no sideways scroll
    finally:
        phone.api("PUT", "/privacy", {"cloud_enabled": False})
        ctx.extras["chatgpt_auth"] = signed_out
        phone.api("PUT", "/profile", {"nickname": "", "age_months": None, "birth_month": ""})


def test_home_battery_card_on_mains_power_says_not_fitted(desktop):
    page = desktop.open("home")
    card = page.locator("section.card", has=page.get_by_role("heading", name="Battery"))
    expect(card).to_contain_text("Not fitted: LittleBot runs on mains power.")
    expect(card.get_by_role("button", name="Show on LittleBot")).to_be_hidden()
    assert "null" not in card.inner_text()


def test_home_battery_card_with_a_battery_fitted(phone):
    """The robot here has no battery monitor, so the status is rewritten to look like a fitted, low pack."""
    import json

    fitted = {"fitted": True, "connected": True, "status": "running", "detail": "ok", "kind": "serial",
              "percent": 18, "voltage": 7.43, "cells": [3.72, 3.71], "temperature_c": 31.5, "charging": False,
              "charged": False, "plugged_in": False, "time_left_minutes": 95, "time_to_full_minutes": None,
              "health": ["low"], "settings": {"low_percent": 20, "critical_percent": 7, "announce_low": True,
                                              "shutdown_when_empty": True, "poweroff_allowed": False}}

    def with_battery(route):
        resp = route.fetch()
        st = resp.json()
        st["power"] = fitted
        route.fulfill(response=resp, body=json.dumps(st))

    page = phone.open("home")
    page.route("**/api/status", with_battery)
    page.reload()
    card = page.locator("section.card", has=page.get_by_role("heading", name="Battery"))
    expect(card.locator(".battery-big")).to_have_text("18%")
    expect(card).to_contain_text("On battery")
    expect(card).to_contain_text("7.43 V (3.72 + 3.71)")
    expect(card).to_contain_text("31.5 °C")
    expect(card).to_contain_text("left")
    expect(card.locator(".banner", has_text="Battery low")).to_be_visible()
    expect(card.get_by_role("button", name="Show on LittleBot")).to_be_visible()
    card.locator("summary", has_text="Battery settings").click()
    expect(card.get_by_label("Low battery warning at")).to_have_value("20")
    assert "null" not in card.inner_text() and "undefined" not in card.inner_text()


@pytest.fixture
def pretends(phone, monkeypatch):
    """A phone, and a LittleBot that only pretends to go into deep sleep: the program itself is tests/test_deep_sleep.py's.
    Its battery is a pretended one, too: plugged in, with a charger that is too weak."""
    import json
    import time

    bot = phone.bot
    phone.power = {
        "fitted": True, "connected": True, "status": "running", "detail": "ok", "kind": "ups_hat_e", "percent": 38,
        "voltage": 14.9, "cells": [3.72, 3.73, 3.72, 3.73], "temperature_c": None, "charging": False, "charged": False,
        "plugged_in": False, "power_in": True, "weak_charger": True, "input_watts": 4.9, "uses_watts": 7.2,
        "battery_watts": -2.3, "time_left_minutes": 540, "time_to_full_minutes": None, "health": ["weak_charger"],
        "settings": {"low_percent": 20, "critical_percent": 7, "announce_low": True, "shutdown_when_empty": True}}
    phone.reachable, phone.asked = True, []
    note = {"since": time.time() - 90, "why": "parent", "percent_before": 38, "watts_before": 7.2, "usb_off": True,
            "usb_why_on": None}

    def now(state: str | None, **more: Any) -> None:
        view = None if state is None else {"state": state} if state == "falling_asleep" else {**note, "state": state, **more}
        monkeypatch.setattr(bot, "deep_sleep", None if view is None or state == "falling_asleep" else object())
        monkeypatch.setattr(bot, "deep_sleep_view", lambda: view)

    monkeypatch.setattr(bot, "request_deep_sleep", lambda reason, **kw: (phone.asked.append("sleep"), now("falling_asleep")))
    monkeypatch.setattr(bot, "request_wake", lambda: (phone.asked.append("wake"), now("waking")))

    def answer(route):
        if not phone.reachable:
            route.abort()
            return
        resp = route.fetch()
        st = resp.json()
        st["power"] = phone.power
        route.fulfill(response=resp, body=json.dumps(st))

    phone.page.route("**/api/status", answer)
    phone.now = now
    now(None)
    yield phone
    phone.reachable = True
    now(None)
    phone.errors[:] = [e for e in phone.errors if "ERR_FAILED" not in e]  # (that was us: not reachable)


def test_deep_sleep_from_a_phone_and_awake_again(pretends):
    phone, page = pretends, pretends.open("home")
    card = page.locator("section.card", has=page.get_by_role("heading", name="Battery"))
    expect(card.locator(".banner", has_text="Plugged in, but the battery still goes down")).to_contain_text("USB-C fast charger")
    expect(card).to_contain_text("Charger too weak")
    expect(card).to_contain_text("Uses 7.2 W · the charger gives 4.9 W")
    expect(card).to_contain_text("9 h")
    dialog = page.locator("#dialog")
    card.get_by_role("button", name="Deep sleep").click()
    expect(dialog).to_contain_text("also when you are away from home")
    dialog.get_by_role("button", name="Cancel").click()
    assert phone.asked == []
    card.get_by_role("button", name="Deep sleep").click()
    dialog.get_by_role("button", name="Deep sleep").click()
    expect(page.get_by_role("heading", name="LittleBot is falling asleep")).to_be_visible()
    expect(page.locator(".topbar")).to_have_count(0)  # no STOP, no pages: there is nothing behind them now
    phone.reachable = False  # it starts again: nobody answers for a while
    page.wait_for_timeout(1800)
    expect(page.get_by_role("heading", name="LittleBot is falling asleep")).to_be_visible()
    phone.now("asleep")
    phone.power |= {"charging": True, "plugged_in": True, "weak_charger": False, "uses_watts": 2.9, "health": [],
                    "time_left_minutes": None, "time_to_full_minutes": 1200}
    phone.reachable = True
    expect(page.get_by_role("heading", name="LittleBot is in deep sleep")).to_be_visible(timeout=10_000)
    here = page.locator(".deep-sleep")
    expect(here).to_contain_text("Uses 2.9 W · the charger gives 4.9 W (awake it used 7.2 W)")
    expect(here).to_contain_text("38%")
    expect(here).to_contain_text("Full in about 20 h")
    assert "null" not in here.inner_text() and "undefined" not in here.inner_text() and phone.asked == ["sleep"]
    page.reload()  # the page begins with it
    page.get_by_role("button", name="Wake up").click()
    expect(page.get_by_role("heading", name="LittleBot is waking up")).to_be_visible()
    expect(page.get_by_role("button", name="Wake up")).to_be_hidden()
    assert _wait(lambda: phone.asked[-1] == "wake")  # (LittleBot answers first, and then does it)
    phone.now(None)
    expect(page.locator(".topbar")).to_be_visible(timeout=10_000)
    expect(page.locator("#toasts")).to_contain_text("LittleBot is awake")
    expect(page.locator("section.card", has=page.get_by_role("heading", name="Battery"))).to_contain_text("38%")
    assert phone.asked == ["sleep", "wake"]


def test_a_littlebot_that_was_sent_into_deep_sleep_elsewhere(pretends):
    """On another phone, or by itself with an empty battery: a dashboard that is open shows it, on whatever page."""
    phone, page = pretends, pretends.open("activities")
    phone.now("asleep", why="battery", usb_off=False, usb_why_on="LittleBot isn't allowed to switch them yet")
    expect(page.get_by_role("heading", name="LittleBot is in deep sleep")).to_be_visible(timeout=10_000)
    here = page.locator(".deep-sleep")
    expect(here).to_contain_text("The battery was empty and the charger is too weak")
    expect(here).to_contain_text("still have power: LittleBot isn't allowed to switch them yet.")
    phone.reachable = False
    expect(page.get_by_role("alert")).to_contain_text("Can't reach LittleBot", timeout=15_000)
    phone.reachable = True
    phone.now(None)
    expect(page.locator(".topbar")).to_be_visible(timeout=15_000)  # somebody else woke it up


def test_settings_have_a_deep_sleep_too_and_one_that_never_begins_is_said(pretends, monkeypatch):
    phone, page = pretends, pretends.open("settings")
    monkeypatch.setattr(phone.bot, "request_deep_sleep", lambda reason, **kw: False)  # (a full memory card)
    card = page.locator("section.card", has=page.get_by_role("heading", name="Deep sleep, restart, shut down"))
    card.get_by_role("button", name="Deep sleep").click()
    page.locator("#dialog").get_by_role("button", name="Deep sleep").click()
    expect(page.get_by_role("heading", name="LittleBot is falling asleep")).to_be_visible()
    expect(page.locator("#toasts")).to_contain_text("didn't go into deep sleep", timeout=20_000)
    expect(page.locator(".topbar")).to_be_visible()


def test_assistant_page_fast_decisions_panel_saves_the_provider_and_modes(phone):
    page = phone.open("assistant")
    panel = page.locator("section.card", has_text="Fast decisions")
    panel.scroll_into_view_if_needed()
    expect(panel).to_be_visible()
    expect(panel.locator("text=No TypeSafe key")).to_be_visible()
    page.select_option("#decide-provider", "jev")
    expect(panel.locator("text=TYPESAFE_API_KEY isn't set")).to_be_visible()  # the key belongs in .env
    page.select_option("#decide-cards", "on")
    expect(page.locator("#decide-cards")).to_have_value("on")
    d = phone.api("GET", "/decide")
    assert d["provider"] == "jev" and d["features"]["cards"]["chosen"] == "on"
    switch = panel.get_by_role("switch", name="Log what each decision was about")
    expect(switch).to_be_checked()
    switch.click(force=True)
    expect(switch).not_to_be_checked()
    assert phone.api("GET", "/decide")["log_context"] is False
    phone.api("PUT", "/decide/settings", {"provider": "off", "modes": {"cards": "shadow"}, "log_context": True})


# ------------------------------------------------- LittleBot looks after itself, night time, backups, the hearing test
def test_home_says_what_is_wrong_and_links_to_where_it_is_put_right(phone):
    import json

    problem = {"key": "camera", "level": "warn", "title": "LittleBot can't see", "fix": "Check the camera's plug.",
               "detail": "no camera found", "page": "camera"}
    problems = [problem]

    def with_problems(route):
        resp = route.fetch()
        st = resp.json()
        st["health"] = {"ok": not problems, "problems": problems}
        route.fulfill(response=resp, body=json.dumps(st))

    page = phone.open("home")
    card = page.locator("#needs-help")
    expect(card).to_be_hidden()  # nothing is wrong with the simulated robot
    page.route("**/api/status", with_problems)
    expect(card).to_be_visible()  # it comes by itself, with the next look at the robot
    expect(card).to_contain_text("LittleBot can't see")
    expect(card).to_contain_text("Check the camera's plug.")
    expect(card).to_contain_text("Found: no camera found")
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")  # no sideways scroll
    problems.clear()
    expect(card).to_be_hidden()  # and goes when things are fine again
    problems.append(problem)
    card.get_by_role("link", name="Open Camera").click()
    expect(page.get_by_role("heading", name="Live view")).to_be_visible()


def test_night_time_is_switched_on_and_set_on_the_settings_page(phone):
    settings = phone.bot.ctx.settings
    before = {k: settings.get(k) for k in ("audio.volume", "display.brightness", "night.start", "night.end")}
    page = phone.open("settings")
    card = page.locator("section.card", has=page.get_by_role("heading", name="Night time"))
    card.scroll_into_view_if_needed()
    switch = card.get_by_role("switch", name="Quieter and darker at night")
    expect(switch).not_to_be_checked()  # off until a parent wants it
    expect(card.get_by_label("From")).to_be_hidden()
    try:
        switch.click(force=True)
        expect(card.get_by_label("From")).to_be_visible()
        assert settings.get("night.enabled") is True
        expect(card.get_by_text(re.compile("^(It begins at|It is night time now)"))).to_be_visible()
        card.get_by_label("From").fill("20:15")
        card.get_by_label("Until").fill("06:45")
        card.get_by_label("Until").blur()
        assert _wait(lambda: (settings.get("night.start"), settings.get("night.end")) == ("20:15", "06:45"))
        assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")  # no sideways scroll
        page.reload()
        expect(card.get_by_label("From")).to_have_value("20:15")
        switch.click(force=True)
        expect(card.get_by_label("From")).to_be_hidden()
        assert settings.get("night.enabled") is False
        assert settings.get("audio.volume") == before["audio.volume"]
        assert settings.get("display.brightness") == before["display.brightness"]
    finally:
        phone.api("PUT", "/system/night", {"enabled": False, "start": before["night.start"],
                                           "end": before["night.end"]})


def test_the_newest_backup_can_be_downloaded(desktop):
    import json

    copy = {"name": "littlebot-2026-12-24-030000.zip", "at": 1787540400, "size": 48_000}
    copies = []

    def answer(route):
        body = {"possible": True, "keep": 7, "copies": copies, "failed": "", "healed": ""}
        route.fulfill(content_type="application/json", body=json.dumps(body))

    desktop.page.route("**/api/system/backups", answer)
    page = desktop.open("settings")
    card = page.locator("section.card", has=page.get_by_role("heading", name="Backups"))
    expect(card).to_contain_text("No copy yet: the first one is made a few minutes after LittleBot starts.")
    download = card.get_by_role("link", name="Download the newest")
    expect(download).to_be_hidden()
    copies.append(copy)
    card.get_by_role("button", name="Back up now").click()
    expect(card).to_contain_text("(47 KB). 1 copy on LittleBot.")
    expect(download).to_have_attribute("href", f"/api/system/backups/{copy['name']}")


def test_the_hearing_test_says_what_to_do_now_and_how_it_went(phone):
    import asyncio
    import threading

    from littlebot.audio.hearing_test import HearingTests, Result, Try

    go = threading.Event()

    class Test:
        def __init__(self, sound: Any, **kw: Any) -> None:
            self.say = kw["say"]

        async def run(self) -> Result:
            self.say("quiet", "Please be quiet for a moment.")
            while not go.is_set():
                await asyncio.sleep(0.01)
            self.say("done", "Thank you! That was all.")
            return Result(ok=True, voice_db=-20, left_db=-60, room_db=-60, tries=[Try(True, 0.4, -22)] * 3)

    ctx = phone.bot.ctx
    ctx.extras["hearing_tests"] = HearingTests(ctx, make=Test)
    page = phone.open("devices")
    card = page.locator("#hearing-test")
    card.scroll_into_view_if_needed()
    start, stop, now = (card.get_by_role("button", name="Start the hearing test"),
                        card.get_by_role("button", name="Stop"), card.locator(".big-step"))
    try:
        phone.api("PUT", "/privacy", {"microphone_enabled": False})
        start.click()  # it can't: it says why
        expect(page.locator("#toasts")).to_contain_text("The microphone is turned off in Privacy.")
        phone.api("PUT", "/privacy", {"microphone_enabled": True})
        start.click()
        expect(now).to_have_text("Please be quiet for a moment.")
        expect(start).to_be_hidden()
        stop.click()  # changed their mind
        expect(start).to_be_visible()
        assert _wait(lambda: ctx.audio.suspended is None)  # LittleBot has its microphone and speaker back
        start.click()
        expect(now).to_have_text("Please be quiet for a moment.")
        page.goto(f"{phone.base}/#/home")  # looking at something else meanwhile doesn't stop it
        expect(page.get_by_role("heading", name="Devices & privacy")).to_be_visible()
        page.goto(f"{phone.base}/#/devices")
        expect(now).to_have_text("Please be quiet for a moment.")
        go.set()
        expect(card).to_contain_text("LittleBot hears you well while it talks")
        expect(card).to_contain_text("You talked over it 3 times: it heard you 3 times")
        expect(start).to_be_visible()
        assert "null" not in card.inner_text() and "undefined" not in card.inner_text()
        assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")  # no sideways scroll
    finally:
        go.set()
        phone.api("PUT", "/privacy", {"microphone_enabled": True})
        assert _wait(lambda: not ctx.extras["hearing_tests"].running)
        del ctx.extras["hearing_tests"]


@pytest.fixture
def gallery(robot, tmp_path):
    """The robot's photos go to a fresh folder for the test (never the checkout's data/gallery)."""
    from littlebot.capture.gallery import Gallery

    svc = robot[0].ctx.capture
    saved = svc.gallery
    svc.gallery = Gallery(tmp_path / "gallery")
    yield svc.gallery
    svc.revoke_shares()  # (their tokens point into the test folder)
    svc.gallery = saved


def test_photos_page_takes_a_photo_and_opens_it_full_screen(phone, gallery):
    page = phone.open("more")
    page.get_by_role("link", name="Photos Pictures and videos LittleBot took").click()  # on a phone: More -> Photos
    expect(page.get_by_role("heading", name="Photos", exact=True)).to_be_visible()
    expect(page.get_by_text("No photos yet.", exact=False)).to_be_visible()
    page.get_by_role("button", name="Take a photo").click()  # the mock camera's picture
    thumbs = page.locator(".pg-thumb")
    expect(thumbs).to_have_count(1, timeout=10000)
    expect(page.locator(".pg-day").first).to_have_text("Today")
    expect(page.get_by_text(re.compile(r"^1 photo · \d+(\.\d)? [KM]B$"))).to_be_visible()
    (item,) = gallery.items()
    assert item.kind == "photo" and item.source == "dashboard" and gallery.file(item).is_file()
    thumbs.first.click()
    viewer = page.get_by_role("dialog", name="Photo")
    expect(viewer).to_be_visible()
    expect(viewer.locator("img.pv-media")).to_be_visible()
    expect(viewer.get_by_role("link", name="Save this photo to this device")).to_have_attribute(
        "href", f"/api/capture/items/{item.id}/file?download=1")
    expect(viewer.get_by_role("button", name="Close")).to_be_focused()
    assert page.evaluate("getComputedStyle(document.documentElement).overflow") == "hidden"  # the page behind stays put
    page.keyboard.press("Escape")
    expect(viewer).to_be_hidden()
    expect(thumbs.first).to_be_focused()  # back where the parent was
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")  # no sideways scroll


def test_photos_viewer_goes_to_the_next_one_shares_a_link_and_deletes(desktop, gallery):
    page = desktop.open("photos")
    for _ in range(2):
        assert desktop.api("POST", "/capture/photo")["ok"]
    thumbs = page.locator(".pg-thumb")
    expect(thumbs).to_have_count(2, timeout=10000)  # the page's own poll picks them up
    thumbs.first.click()
    viewer = page.get_by_role("dialog", name="Photo")
    expect(viewer.get_by_text("1 of 2", exact=False)).to_be_visible()
    page.keyboard.press("ArrowRight")
    expect(viewer.get_by_text("2 of 2", exact=False)).to_be_visible()
    expect(viewer.get_by_role("button", name="Next (older)")).to_be_disabled()
    viewer.get_by_role("button", name="Share link").click()
    expect(viewer.locator("img.pv-qr")).to_have_attribute("src", re.compile(r"^data:image/svg\+xml;base64,"))
    expect(viewer.get_by_role("textbox", name="Share link")).to_have_value(re.compile(r"/share/[A-Za-z0-9_-]{16,}$"))
    viewer.get_by_role("button", name="Delete").click()
    dialog = page.locator("#dialog")
    expect(dialog.get_by_role("heading", name="Delete this photo?")).to_be_visible()
    dialog.get_by_role("button", name="Delete").click()
    expect(thumbs).to_have_count(1)
    expect(viewer.get_by_text("The photo was deleted.")).to_be_visible()
    expect(viewer.get_by_text("1 of 1", exact=False)).to_be_visible()  # moved to the one that's left
    assert len(gallery.items()) == 1
    viewer.get_by_role("button", name="Close").click()
    expect(viewer).to_be_hidden()


def test_one_tap_stops_listening_and_one_tap_listens_again_on_a_phone(phone):
    page = phone.open("home")
    btn = page.locator("button.listen-btn")
    expect(btn).to_be_visible()
    expect(btn).to_have_attribute("aria-pressed", "false")
    btn.click()
    expect(btn).to_have_attribute("aria-pressed", "true")
    expect(btn).to_have_class(re.compile(r"\boff\b"))
    assert phone.bot.ctx.privacy.microphone_enabled is False
    page.screenshot(path=os.environ.get("LITTLEBOT_SHOT_DIR", "/tmp") + "/listen_off_phone.png")
    btn.click()
    expect(btn).to_have_attribute("aria-pressed", "false")
    assert phone.bot.ctx.privacy.microphone_enabled is True


def test_the_home_cameras_card_says_how_to_set_one_up(desktop):
    page = desktop.open("assistant")
    card = page.locator("section.card", has=page.locator("h2", has_text="Home cameras"))
    expect(card).to_be_visible()
    expect(card).to_contain_text("setup_camera.py")


# ---------------------------------------------------------------- talking to it from away, in the dark
# Every text whose contrast to what is really painted behind it is under ``least`` (the WCAG's formula, 1 to 21).
HARD_TO_READ = r"""(least) => {
  const rgba = (c) => { const [r, g, b, a = 1] = c.replace(/^color\(srgb/, '').match(/[\d.]+/g).map(Number);
    return c.startsWith('color(') ? [r * 255, g * 255, b * 255, a] : [r, g, b, a]; };
  const over = (top, under) => [0, 1, 2].map((i) => top[i] * top[3] + under[i] * (1 - top[3])).concat(1);
  const part = (v) => v <= .03928 ? v / 12.92 : ((v + .055) / 1.055) ** 2.4;
  const light = ([r, g, b]) => .2126 * part(r / 255) + .7152 * part(g / 255) + .0722 * part(b / 255);
  const bad = [], walk = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
  while (walk.nextNode()) {
    const text = walk.currentNode.textContent.trim(), el = walk.currentNode.parentElement;
    if (!text || el.closest('script, style, option, [disabled]') || el.getBoundingClientRect().width <= 1
        || !el.checkVisibility({ checkOpacity: true, checkVisibilityCSS: true })) continue;
    const layers = []; let seen = 1, picture = false;
    for (let e = el; e; e = e.parentElement) {
      const s = getComputedStyle(e), c = rgba(s.backgroundColor);
      seen *= Number(s.opacity);
      if (layers.some((l) => l[3] >= 1)) continue;  // (what is behind a solid colour doesn't show)
      picture = picture || s.backgroundImage !== 'none';
      layers.push(c);
    }
    if (picture) continue;
    const back = layers.reduceRight((under, c) => over(c, under), [255, 255, 255, 1]);
    const [r, g, b, a] = rgba(getComputedStyle(el).color), front = over([r, g, b, a * seen], back);
    const [hi, lo] = [light(front), light(back)].sort((x, y) => y - x), contrast = (hi + .05) / (lo + .05);
    if (contrast < least) bad.push(`${contrast.toFixed(1)}: ${text.slice(0, 40)}`);
  }
  return bad; }"""
ALL_PAGES = ("home", "assistant", "activities", "media", "photos", "face", "camera", "games", "profile", "privacy",
             "devices", "simulator", "keys", "settings", "more")


class PutsACardUp:
    """A text model that calls the real tool and answers with what the tool said."""

    name = model = "stand-in"

    async def reply(self, messages: Any, *, run_tool: Any = None, on_delta: Any = None, **kw: Any) -> Any:
        from littlebot.brain.providers.base import ProviderReply

        said = await run_tool("show_on_screen", {"card": "facts", "fields": {
            "title": "Butterflies", "facts": ["They taste with their feet", "A butterfly has four wings"]}})
        on_delta(said)
        return ProviderReply(text=said)


@pytest.fixture
def dark_phone(browser, robot, monkeypatch):
    """A phone in dark mode, and a LittleBot that fell asleep after its quiet minutes."""
    from littlebot.assistant.agent import Brain
    from littlebot.core.state import RobotState

    bot = robot[0]
    ctx = bot.ctx

    async def state(asleep: bool) -> None:
        if asleep:
            ctx.state.transition(RobotState.SLEEPING, "idle timeout")
        else:
            ctx.screens.close("test over")
            ctx.state.to_idle("test over")

    monkeypatch.setattr(ctx.assistant, "brain", Brain(ctx, provider=PutsACardUp()))
    ctx.privacy.set(cloud_enabled=True)
    bot.runtime.run(state(asleep=True))
    p = Parent(browser, robot, PHONE, scheme="dark")
    yield p
    ctx.privacy.set(cloud_enabled=False)
    bot.runtime.run(state(asleep=False))
    assert p.errors == []
    p.close()


def test_a_card_asked_for_from_a_phone_while_it_sleeps_in_dark_mode(dark_phone):
    """Two things the owner saw at once, away from home (2026-12-25): "the screen is busy" for every card (LittleBot
    had only fallen asleep), and light bubbles with almost white words in them."""
    from littlebot.core.state import RobotState

    ctx, page = dark_phone.bot.ctx, dark_phone.open("assistant")
    page.get_by_role("button", name="Show LittleBot’s screen").click()
    expect(page.locator(".brand-state")).to_contain_text("Sleeping")
    question = page.get_by_placeholder("Ask LittleBot anything")
    question.fill("Show me something about butterflies on your screen")
    question.press("Enter")
    answer = page.locator(".chat-msg.robot").last
    expect(answer).to_contain_text("ok: on the screen now")
    expect(page.locator(".brand-state")).not_to_contain_text("Sleeping")
    assert ctx.state.state == RobotState.IDLE and ctx.screens.current.title == "Butterflies"
    # what was asked and answered can be read
    assert page.locator(".chat-msg").count() == 2
    assert [t for t in page.evaluate(HARD_TO_READ, 7) if "butterfl" in t.lower() or "on the screen" in t] == []
    # the box to type in has the row to itself on a phone, Talk and Send the one below
    box, row = question.bounding_box(), page.locator(".ask-row").bounding_box()
    talk, send = (page.locator(".ask-row").get_by_role("button", name=n).bounding_box() for n in ("Talk", "Send"))
    assert box["width"] > row["width"] - 2
    assert talk["y"] >= box["y"] + box["height"] and abs(talk["y"] - send["y"]) < 2


@pytest.mark.parametrize("scheme", ["dark", "light"])
def test_every_page_can_be_read_on_a_phone(browser, robot, scheme):
    """No text under 3:1 (large bold words like STOP are the lowest), and nothing wider than the screen."""
    p = Parent(browser, robot, PHONE, scheme=scheme)
    found = {}
    for name in ALL_PAGES:
        page = p.open(name)
        page.wait_for_function("() => document.querySelector('#view').innerText.length > 60")
        page.evaluate("() => document.querySelectorAll('details').forEach((d) => { d.open = true; })")
        page.wait_for_timeout(300)
        too_wide = page.evaluate("() => document.documentElement.scrollWidth - window.innerWidth")
        if (bad := page.evaluate(HARD_TO_READ, 3)) or too_wide > 0:
            found[name] = bad, too_wide
    assert found == {} and p.errors == []
    p.close()
