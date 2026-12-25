"""Dashboard: the hearing test (``/api/audio/hearing-test``, littlebot/audio/hearing_test.py): only for the parent, one
at a time, never during a conversation, and the microphone and speaker always come back."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

from littlebot.audio import hearing_test
from littlebot.audio.hearing_test import HearingTests, Result, Try
from littlebot.core.arbiter import Priority, Resource
from littlebot.testing import FakeAudio

URL = "/api/audio/hearing-test"


class Audio(FakeAudio):
    def __init__(self) -> None:
        super().__init__()
        self.lent: list[str] = []
        self.suspended: str | None = None
        self.sound: Any = object()

    def sound_process(self) -> Any:
        return self.sound

    async def suspend(self, owner: str) -> None:
        self.suspended = owner
        self.lent.append(owner)

    def resume(self, owner: str) -> None:
        assert self.suspended == owner
        self.suspended = None


class Test:
    """HearingTest's stand-in: says the first step, then waits for ``go``."""

    __test__ = False
    go: asyncio.Event
    fails = False
    given: dict[str, Any] = {}

    def __init__(self, sound: Any, **kw: Any) -> None:
        Test.given = {"sound": sound, **kw}
        self.say = kw["say"]

    async def run(self) -> Result:
        self.say("quiet", "Please be quiet for a moment.")
        await Test.go.wait()
        if Test.fails:
            raise RuntimeError("broken")
        self.say("done", "Thank you! That was all.")
        return Result(ok=True, voice_db=-20, left_db=-60, room_db=-60, tries=[Try(True, 0.4, -22)] * 3)


@pytest.fixture
def tests(dctx) -> HearingTests:
    Test.go, Test.fails = asyncio.Event(), False
    dctx.audio = Audio()
    t = dctx.extras["hearing_tests"] = HearingTests(dctx, make=Test)
    return t


async def until_over(authed) -> dict[str, Any]:
    for _ in range(100):
        d = (await authed.get(URL)).json()
        if not d["running"]:
            return d
        await asyncio.sleep(0.01)
    raise AssertionError("still running")


async def test_only_the_parent(client, tests):
    assert (await client.get(URL)).status_code == 401
    assert (await client.post(URL)).status_code in (401, 403)


async def test_it_runs_once_at_a_time_and_gives_the_devices_back(authed, dctx, tests):
    assert (await authed.get(URL)).json()["why_not"] is None
    assert (await authed.post(URL)).json()["running"]
    for _ in range(500):
        d = (await authed.get(URL)).json()
        if d["step"] != "start":
            break
        await asyncio.sleep(0.01)
    assert d["running"] and d["step"] == "quiet" and d["text"] == "Please be quiet for a moment."
    assert dctx.audio.suspended == "hearing test" and dctx.arbiter.holder(Resource.MICROPHONE).owner == "hearing test"
    again = await authed.post(URL)
    assert again.status_code == 409 and "running already" in again.json()["detail"]
    Test.go.set()
    d = await until_over(authed)
    assert d["result"]["verdict"] == "good" and d["result"]["found"] and d["step"] == "done"
    assert dctx.audio.suspended is None and dctx.arbiter.holder(Resource.MICROPHONE) is None
    assert Test.given["sound"] is dctx.audio.sound and 0 < Test.given["volume"] <= dctx.config.audio.speaker.max_volume
    assert Test.given["mic"] == dctx.config.audio.microphone.device and len(Test.given["voice"]) > 48000


async def test_the_last_result_is_still_there_after_a_restart(authed, dctx, tests):
    assert (await authed.get(URL)).json()["result"] is None
    Test.go.set()
    await authed.post(URL)
    d = await until_over(authed)
    dctx.extras["hearing_tests"] = HearingTests(dctx, make=Test)
    again = (await authed.get(URL)).json()
    assert again["result"] == d["result"] and again["result"]["at"] > 1e9 and not again["running"]
    Test.fails = True  # a test that didn't work says so, and isn't remembered
    await authed.post(URL)
    assert (await until_over(authed))["result"]["verdict"] == "failed"
    dctx.extras["hearing_tests"] = HearingTests(dctx, make=Test)
    assert (await authed.get(URL)).json()["result"]["verdict"] == "good"


async def test_settings_left_over_from_trying_things_out_are_pointed_out(authed, dctx, tests):
    dctx.config.chatgpt.live_barge_in = "off"
    dctx.audio.ears_between = lambda: False
    Test.go.set()
    await authed.post(URL)
    tips = " ".join((await until_over(authed))["result"]["tips"])
    assert "chatgpt.live_barge_in auto" in tips and "setup_echo_cancel.sh" in tips and "restart littlebot" in tips


async def test_the_microphone_turned_off_in_privacy_ends_it(authed, dctx, tests):
    await authed.post(URL)
    await asyncio.sleep(0.05)
    dctx.privacy.set(camera_enabled=False)  # that is nothing to it
    await asyncio.sleep(0.05)
    assert (await authed.get(URL)).json()["running"]
    dctx.privacy.set(microphone_enabled=False)
    d = await until_over(authed)
    assert d["step"] == "stopped" and dctx.audio.suspended is None
    dctx.privacy.set(microphone_enabled=True)
    before = dctx.bus.subscriber_count()
    Test.go.set()
    await authed.post(URL)
    await until_over(authed)
    assert dctx.bus.subscriber_count() == before


async def test_stopped_or_broken_the_devices_come_back_too(authed, dctx, tests):
    await authed.post(URL)
    await asyncio.sleep(0.05)
    await authed.post(f"{URL}/stop")
    d = await until_over(authed)
    assert d["result"] is None and d["step"] == "stopped" and dctx.audio.suspended is None
    Test.fails = True
    Test.go.set()
    await authed.post(URL)
    d = await until_over(authed)
    assert d["result"]["verdict"] == "failed" and dctx.audio.suspended is None
    assert dctx.arbiter.holder(Resource.AUDIO_OUT) is None


async def test_the_stop_button_ends_it(authed, dctx, tests):
    await authed.post(URL)
    await asyncio.sleep(0.05)
    dctx.arbiter.preempt_all(by="parent stop")
    d = await until_over(authed)
    assert d["step"] == "stopped" and dctx.audio.suspended is None


async def test_when_it_cannot_start_it_says_why(authed, dctx, tests):
    dctx.audio.sound = None
    assert "set_config.py audio.ears auto" in (await authed.post(URL)).json()["detail"]
    dctx.audio.sound = object()
    lease = dctx.arbiter.acquire("live", [Resource.MICROPHONE], Priority.PARENT)
    r = await authed.post(URL)
    assert r.status_code == 409 and "conversation" in r.json()["detail"] and lease.active  # it goes on undisturbed
    lease.release()
    dctx.settings.set("privacy.microphone_enabled", False)
    assert "Privacy" in (await authed.post(URL)).json()["detail"]
    dctx.audio = None
    assert "no working audio" in (await authed.get(URL)).json()["why_not"]
    assert dctx.extras["hearing_tests"] is hearing_test.of(dctx)
