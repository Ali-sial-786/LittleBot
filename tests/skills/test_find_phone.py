"""Find my phone (littlebot/skills/find_phone.py): Apple's Find My with a stand-in for pyicloud, and the loud alert
through the phone's ntfy app."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import pytest

from littlebot.assistant.who import Who
from littlebot.skills import find_my_apple as apple
from littlebot.skills.find_my_apple import AppleDevice, AppleFindMy, AppleUnavailable
from littlebot.skills.find_phone import FindPhone, kind_of, pick
from littlebot.testing import make_test_context
from littlebot.vision.faces import PeopleStore


# ------------------------------------------------------------ stand-ins
class FakeDevice:
    def __init__(self, id: str, name: str, kind: str = "iPhone", *, status: str = "200", snd: bool = True) -> None:
        self.data = {"id": id, "name": name, "deviceClass": kind, "deviceDisplayName": f"{kind} 15",
                     "deviceStatus": status, "features": {"SND": snd}}
        self.rang: list[str] = []

    def play_sound(self, subject: str = "") -> None:
        self.rang.append(subject)


class FakeDevices:
    def __init__(self, devices: list[FakeDevice]) -> None:
        self.items = {d.data["id"]: d for d in devices}
        self.refreshed = 0

    def __iter__(self) -> Any:
        return iter(self.items.values())

    def __getitem__(self, key: str) -> FakeDevice:
        return self.items[key]

    def refresh(self, locate: bool = True) -> None:
        self.refreshed += 1


class FakeICloud:
    def __init__(self, devices: list[FakeDevice]) -> None:
        self.devices = FakeDevices(devices)


class FakePush:
    def __init__(self, own: list[int] = (), family: bool = False, blocked: str | None = None) -> None:
        self.own, self.family, self.blocked = list(own), family, blocked
        self.sent: list[dict[str, Any]] = []
        self.last_error: str | None = None

    def person_ids(self) -> list[int]:
        return list(self.own)

    def topic(self, person_id: int | None = None) -> str:
        return "t" if (self.family if person_id is None else person_id in self.own) else ""

    def set_up(self, person_id: int | None = None) -> bool:
        return bool(self.own) or self.family

    def blocked_reason(self, to: int | None = None) -> str | None:
        return self.blocked

    async def send(self, title: str, message: str, **kw: Any) -> bool:
        self.sent.append({"title": title, **kw})
        return True


class Assistant:
    def __init__(self, who: Who | None) -> None:
        self.who = who

    async def identify_speaker(self) -> Who | None:
        return self.who


def _skill(tmp_path: Path, *, devices: list[FakeDevice] | None = None, push: FakePush | None = None,
           speaker: str | None = None, **skills: Any) -> tuple[FindPhone, Any, dict[str, dict[str, Any]]]:
    ctx = make_test_context(skills=skills) if skills else make_test_context()
    ctx.privacy.set(cloud_enabled=True)
    ctx.extras["icloud_dir"] = str(tmp_path / "icloud")
    store = PeopleStore(ctx.db)
    people = {n: store.add_person(n, r) for n, r in (("Ali", "dad"), ("Sara", "mum"))}
    icloud = FakeICloud(devices) if devices is not None else None
    if icloud is not None:
        apple.save_account(tmp_path / "icloud", "someone@example.com")
    find_my = AppleFindMy(ctx, service=lambda _account, _path: icloud)
    who = people.get(speaker) if speaker else None
    ctx.assistant = Assistant(Who(who["id"], who["name"], who["role"], "voice", True) if who else None)
    return FindPhone(ctx, apple=find_my, push=push or FakePush()), icloud, people


# ------------------------------------------------------------ picking the device
def test_what_they_are_looking_for() -> None:
    assert [kind_of(w) for w in ("", "my phone", "the iPad", "her watch", "AirPods", "my laptop")] == [
        "iPhone", "iPhone", "iPad", "Watch", "Accessory", "Mac"]


def test_the_device_named_for_them_else_the_only_one_of_its_kind() -> None:
    a, s, pad = AppleDevice("1", "Ali’s iPhone", "iPhone"), AppleDevice("2", "Sara's iPhone", "iPhone"), \
        AppleDevice("3", "Kitchen iPad", "iPad")
    assert pick([a, s, pad], "iPhone", "Ali") == [a]
    assert pick([a, s, pad], "iPhone", "sara ahmed") == [s]
    assert pick([a, s, pad], "iPhone", None) == [a, s]  # not clear: the skill asks which
    assert pick([a, s, pad], "iPad", "Ali") == [pad]  # the only iPad, whoever asks
    assert pick([a, s, pad], "iPhone", None, "sara's iphone") == [s]
    assert pick([a, s, pad], "Watch", "Ali") == []
    assert pick([AppleDevice("9", "Ali's iPhone", "iPhone", can_ring=False)], "iPhone", "Ali") == []


# ------------------------------------------------------------ Apple's Find My
async def test_my_phone_rings_through_find_my(tmp_path: Path) -> None:
    devices = [FakeDevice("a", "Ali's iPhone"), FakeDevice("s", "Sara's iPhone"), FakeDevice("p", "iPad", "iPad")]
    skill, icloud, _ = _skill(tmp_path, devices=devices, speaker="Ali")
    assert skill.available() and skill.tools()[0]["name"] == "find_phone"
    out = await skill.run("find_phone", {"whose": "my"})
    assert out.startswith("ok: Ali's iPhone is ringing now through Apple's Find My")
    assert devices[0].rang and not devices[1].rang
    out = await skill.run("find_phone", {"whose": "my wife's"})
    assert "Sara's iPhone is ringing" in out and devices[1].rang
    out = await skill.run("find_phone", {"what": "iPad"})
    assert "iPad is ringing" in out and devices[2].rang


async def test_when_it_cant_tell_whose_it_lists_the_devices_to_choose_from(tmp_path: Path) -> None:
    devices = [FakeDevice("a", "Ali's iPhone"), FakeDevice("s", "Sara's iPhone")]
    skill, _, _ = _skill(tmp_path, devices=devices)  # nobody recognised
    out = await skill.run("find_phone", {})
    assert out.startswith("ok: more than one fits: Ali's iPhone, Sara's iPhone") and not devices[0].rang
    out = await skill.run("find_phone", {"device": "Sara's iPhone"})
    assert "Sara's iPhone is ringing" in out and devices[1].rang and not devices[0].rang


async def test_an_iphone_that_isnt_reachable_rings_when_it_is_back(tmp_path: Path) -> None:
    skill, _, _ = _skill(tmp_path, devices=[FakeDevice("a", "Ali's iPhone", status="203")], speaker="Ali")
    assert "as soon as it is back online" in await skill.run("find_phone", {"whose": "my"})


async def test_never_someone_elses_iphone_for_a_person_without_one(tmp_path: Path) -> None:
    devices = [FakeDevice("s", "Sara's iPhone")]
    push = FakePush(own=[], family=False)
    skill, _, _ = _skill(tmp_path, devices=devices, push=push, speaker="Ali")
    out = await skill.run("find_phone", {"whose": "my"})
    assert out.startswith("error: LittleBot can't ring Ali's phone") and not devices[0].rang


async def test_an_ended_sign_in_is_said_and_the_alert_is_used_instead(tmp_path: Path) -> None:
    push = FakePush(own=[1])
    skill, _, people = _skill(tmp_path, devices=[], push=push, speaker="Ali", find_phone_ring_seconds=0)

    def signed_out(_account: str, _path: Path) -> Any:
        raise AppleUnavailable("signed_out")

    skill.apple._make = signed_out
    out = await skill.run("find_phone", {"whose": "my"})
    assert out.startswith("ok: a loud alert is going to Ali's phone") and push.sent[0]["to"] == people["Ali"]["id"]
    assert skill.apple.last_error == "signed_out"
    push.own = []
    out = await skill.run("find_phone", {"whose": "my"})
    assert out.startswith("error") and "sign-in to Apple's Find My has ended" in out


async def test_pyiclouds_own_errors_never_break_the_turn(tmp_path: Path) -> None:
    skill, icloud, _ = _skill(tmp_path, devices=[FakeDevice("a", "Ali's iPhone")], speaker="Ali")

    class PyiCloud2FARequiredException(Exception):
        pass

    def boom(subject: str = "") -> None:
        raise PyiCloud2FARequiredException("account someone@example.com needs a code")

    icloud.devices.items["a"].play_sound = boom
    out = await skill.run("find_phone", {"whose": "my"})
    assert out.startswith("error") and "sign-in to Apple's Find My has ended" in out
    assert "example.com" not in out


def test_the_apple_id_is_kept_privately_and_sign_out_deletes_it(tmp_path: Path) -> None:
    folder = tmp_path / "icloud"
    apple.save_account(folder, " someone@example.com ")
    assert apple.read_account(folder) == "someone@example.com"
    assert apple.sign_out(folder) and not folder.exists() and apple.read_account(folder) == ""
    assert not apple.sign_out(folder)


def test_without_pyicloud_it_says_what_to_install(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import sys

    monkeypatch.setitem(sys.modules, "pyicloud", None)  # as if not installed
    with pytest.raises(AppleUnavailable) as e:
        apple.make_service("someone@example.com", tmp_path / "icloud")
    assert e.value.reason == "not_installed"


# ------------------------------------------------------------ the loud alert (ntfy)
async def test_a_phone_with_the_app_gets_a_loud_alert_again_and_again_until_found(tmp_path: Path,
                                                                                    monkeypatch: Any) -> None:
    monkeypatch.setattr("littlebot.skills.find_phone.ALERT_EVERY_S", 0.05)
    push = FakePush(own=[1, 2])
    skill, _, people = _skill(tmp_path, push=push, speaker="Sara", find_phone_ring_seconds=30)
    out = await skill.run("find_phone", {"whose": "my"})
    assert out.startswith("ok: a loud alert is going to Sara's phone") and "may be quiet" in out
    assert push.sent[0]["priority"] == "urgent" and push.sent[0]["to"] == people["Sara"]["id"]
    await asyncio.sleep(0.2)
    assert len(push.sent) >= 3  # it keeps going
    assert (await skill.run("find_phone", {"stop": True})) == "ok: stopped ringing"
    n = len(push.sent)
    await asyncio.sleep(0.15)
    assert len(push.sent) == n
    assert "nothing of LittleBot's is ringing" in await skill.run("find_phone", {"stop": True})


async def test_whose_phone_is_asked_when_nobody_is_recognised_and_there_are_two(tmp_path: Path) -> None:
    push = FakePush(own=[1, 2])
    skill, _, _ = _skill(tmp_path, push=push, find_phone_ring_seconds=0)
    out = await skill.run("find_phone", {})
    assert out.startswith("ok: it isn't clear whose phone: ask whose (Ali's, Sara's)") and not push.sent
    out = await skill.run("find_phone", {"whose": "Ali's"})
    assert "Ali's phone" in out and push.sent[0]["to"] == 1


async def test_the_only_phone_rings_whoever_asks(tmp_path: Path) -> None:
    push = FakePush(family=True)
    skill, _, _ = _skill(tmp_path, push=push, find_phone_ring_seconds=0)
    assert (await skill.run("find_phone", {})).startswith("ok: a loud alert is going to the phone")
    assert push.sent[0]["to"] is None


async def test_nothing_set_up_or_switched_off_means_no_tool(tmp_path: Path) -> None:
    skill, _, _ = _skill(tmp_path)
    assert not skill.available()
    skill, _, _ = _skill(tmp_path, push=FakePush(family=True), find_phone=False)
    assert not skill.available()


async def test_offline_mode_stops_both_ways(tmp_path: Path) -> None:
    push = FakePush(own=[1], blocked="cloud_off")
    skill, icloud, _ = _skill(tmp_path, devices=[FakeDevice("a", "Ali's iPhone")], push=push, speaker="Ali")
    skill.ctx.privacy.set(cloud_enabled=False)
    out = await skill.run("find_phone", {"whose": "my"})
    assert out.startswith("error") and "cloud communication is switched off" in out
    assert not icloud.devices.items["a"].rang and not push.sent


def test_the_skill_is_one_of_littlebots() -> None:
    from littlebot.skills.hub import SKILLS

    assert ("littlebot.skills.find_phone", "FindPhone") in SKILLS


def test_the_sign_in_scripts_second_step_takes_apples_code(capsys: Any) -> None:
    import importlib.util

    path = Path(__file__).resolve().parents[2] / "scripts" / "setup_find_my.py"
    spec = importlib.util.spec_from_file_location("setup_find_my", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)

    class Api:
        requires_2fa, requires_2sa, is_trusted_session = True, False, False
        asked = trusted = 0

        def request_2fa_code(self) -> bool:
            self.asked += 1
            return True

        def validate_2fa_code(self, code: str) -> bool:
            return code == "123456"

        def trust_session(self) -> bool:
            self.trusted += 1
            return True

    api = Api()
    assert mod.second_step(api, ask=lambda _prompt: "123 456") and api.asked == 1 and api.trusted == 1
    assert not mod.second_step(Api(), ask=lambda _prompt: "000000")
    assert "didn't accept" in capsys.readouterr().out

    class NoSecondStep:
        requires_2fa = requires_2sa = False

    assert mod.second_step(NoSecondStep(), ask=lambda _prompt: "")
