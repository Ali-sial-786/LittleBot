"""The motor pack (6 x AA, read by the base): the link keeps the base's B / LOWBAT replies, MotorPack turns readings
into a level and a between-runs drop, and the motion controller says so and switches the motors off when it's empty."""

from __future__ import annotations

import json
import logging
import os
import time
from pathlib import Path
from typing import Any

import pytest

from littlebot.motion.controller import ARMED_KEY
from littlebot.motion.pack import SAY, MotorPack
from littlebot.motion.rp2040 import RP2040Link

from motion_testkit import REAL_BASE, FakeLink
from test_motion_rp2040_wheels import FakeBase


# ----------------------------------------------------------------- the link: B and LOWBAT from the base
class PackBase(FakeBase):
    """A fake base that also answers ``B`` with ``self.volts`` ("null": no reading)."""

    volts = "7.85"

    def _run(self) -> None:  # FakeBase's loop, plus B
        import select

        buf = b""
        while not self._stop:
            r, _, _ = select.select([self.master], [], [], 0.02)
            if not r:
                continue
            try:
                buf += os.read(self.master, 1024)
            except OSError:
                return
            while b"\n" in buf:
                line, buf = buf.split(b"\n", 1)
                text = line.decode().strip()
                self.lines.append(text)
                if text == "PING":
                    os.write(self.master, b"PONG littlebot-base 1\n")
                elif text == "B":
                    os.write(self.master, f"B {self.volts}\n".encode())


@pytest.fixture
def pack_base():
    if not hasattr(os, "openpty"):
        pytest.skip("needs a pty (not on Windows)")
    b = PackBase()
    yield b
    b.close()


def test_the_link_reads_the_pack_and_hears_lowbat(pack_base: PackBase) -> None:
    link = RP2040Link("/dev/pty", opener=lambda _p: pack_base.slave, probe_s=0.5)
    try:
        assert link.read_pack(1.0) == pytest.approx(7.85)
        assert link.describe()["pack_volts"] == pytest.approx(7.85)
        pack_base.volts = "null"
        assert link.read_pack(1.0) is None  # the base has no reading (its sense wires)
        assert link.lowbat_recent() is False
        os.write(pack_base.master, b"LOWBAT 5.62\nOK\n")  # the base holds the wheels still: kept, not dropped
        time.sleep(0.05)
        link.send("STOP")  # any write reads what came in first
        assert link.lowbat_recent() is True and link.pack_volts == pytest.approx(5.62)
        os.write(pack_base.master, b"T 1000 5 -3 6.1")  # half a line: kept until its end comes
        time.sleep(0.05)
        link.send("STOP")
        os.write(pack_base.master, b"4\n")
        time.sleep(0.05)
        link.send("STOP")
        assert link.pack_volts == pytest.approx(6.14)
    finally:
        link.close()
    assert link.read_pack(0.1) is None  # closed: no answer, no exception


# ----------------------------------------------------------------- MotorPack: the levels
class Readings:
    def __init__(self, *values: float | None) -> None:
        self.values = list(values)
        self.lowbat = False

    def __call__(self) -> float | None:
        return self.values.pop(0)


def pack(*values: float | None, path: Path | None = None, now: list[float] | None = None) -> tuple[MotorPack, Readings]:
    r = Readings(*values)
    clock = now if now is not None else [1_000_000.0]
    return MotorPack(r, low_volts=6.6, empty_volts=6.0, path=path, lowbat=lambda: r.lowbat,
                     now=lambda: clock[0]), r


def test_levels_fall_on_the_second_reading_and_rise_only_clearly_above_the_line() -> None:
    p, _ = pack(7.9, 6.4, 7.0, 6.4, 6.3, 5.9, 5.8, 6.1, 6.4, 6.95)
    assert p.check() is None and p.level == "ok" and p.volts == 7.9
    assert p.check() is None and p.level == "ok"  # one low reading: a wheel starting, maybe
    assert p.check() is None and p.level == "ok"  # it was: back up
    assert p.check() is None and p.level == "ok"
    assert p.check() == "low" and p.level == "low"  # two in a row: low (said once)
    assert p.check() is None and p.level == "low"
    assert p.check() == "empty" and p.level == "empty"
    assert p.check() is None and p.level == "empty"  # 6.1: just above the line is not enough
    assert p.check() is None and p.level == "low"  # 6.4: 0.3 V above it
    assert p.check() is None and p.level == "ok"  # 6.95: clearly charged again
    st = p.status()
    assert st["volts"] == 6.95 and st["level"] == "ok" and st["low_volts"] == 6.6 and st["empty_volts"] == 6.0


def test_a_low_pack_at_start_is_said_and_lowbat_means_empty() -> None:
    p, r = pack(6.3, 5.7, 5.7, None, None)
    assert p.check() == "low"  # the first reading counts as it is
    r.lowbat = True
    assert p.check() is None  # LOWBAT once: confirmed by the next
    assert p.check() == "empty"
    # LOWBAT from a base that gives no voltage is not believed (it can't measure the pack: the motors were switched
    # off with the pack at over 8 V on a meter; the robot, 2026-12-08), from the start or later
    assert p.check() is None and p.level == "unknown"
    blind, rb = pack(None, None, None)
    rb.lowbat = True
    assert [blind.check(), blind.check(), blind.check()] == [None, None, None] and blind.level == "unknown"
    # and an empty pack at the start switches the motors off only on the second reading in a row
    e, _ = pack(5.2, 7.9)
    assert e.check() is None and e.check() is None and e.level == "ok"
    q, _ = pack(None)
    assert q.check() is None and q.level == "unknown" and q.volts is None  # switched off: no reading, no alarm


# ----------------------------------------------------------------- between runs
def test_what_the_pack_lost_while_littlebot_was_stopped(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    path = tmp_path / "motor_pack.json"
    now = [1_000_000.0]
    path.write_text(json.dumps({"volts": 7.9, "at": now[0] - 20 * 3600}))
    p, _ = pack(5.2, 5.2, path=path, now=now)
    with caplog.at_level(logging.INFO, logger="littlebot.motion.pack"):
        assert p.check() is None  # (empty: confirmed by the next reading)
    ws = p.status()["while_stopped"]
    assert ws["from"] == 7.9 and ws["to"] == 5.2 and ws["hours"] == 20.0 and ws["lost"] == 2.7 and ws["drained"]
    assert "lost 2.70 V while LittleBot was stopped" in caplog.text
    assert json.loads(path.read_text()) == {"volts": 5.2, "at": now[0]}  # the newest reading is kept
    now[0] += 60
    assert p.check() == "empty"
    assert p.while_stopped == ws  # compared once, at the first reading


@pytest.mark.parametrize("was,now_v,drained,words", [
    (8.65, 8.3, False, "held its charge"),  # a fresh charge settling
    (7.6, 7.55, False, "held its charge"),
    (7.6, 7.2, True, "lost 0.40 V"),
    (6.2, 8.5, False, "charged in between"),
])
def test_settling_holding_and_charging_are_not_a_drain(tmp_path: Path, caplog: pytest.LogCaptureFixture,
                                                       was: float, now_v: float, drained: bool, words: str) -> None:
    path = tmp_path / "motor_pack.json"
    now = [1_000_000.0]
    path.write_text(json.dumps({"volts": was, "at": now[0] - 8 * 3600}))
    p, _ = pack(now_v, path=path, now=now)
    with caplog.at_level(logging.INFO, logger="littlebot.motion.pack"):
        p.check()
    assert p.while_stopped is not None and p.while_stopped["drained"] is drained and words in caplog.text


def test_a_short_stop_is_not_compared_and_a_broken_file_is_ignored(tmp_path: Path) -> None:
    path = tmp_path / "motor_pack.json"
    now = [1_000_000.0]
    path.write_text(json.dumps({"volts": 7.9, "at": now[0] - 600}))  # restarted after 10 minutes
    p, _ = pack(7.0, path=path, now=now)
    p.check()
    assert p.while_stopped is None
    path.write_text("not json")
    q, _ = pack(7.0, path=path, now=now)
    q.check()
    assert q.while_stopped is None and json.loads(path.read_text())["volts"] == 7.0


# ----------------------------------------------------------------- the motion controller
class PackLink(FakeLink):
    def __init__(self, *volts: float | None) -> None:
        super().__init__()
        self.volts = list(volts)

    def read_pack(self, timeout_s: float = 0.5) -> float | None:
        return self.volts.pop(0) if len(self.volts) > 1 else self.volts[0]

    def lowbat_recent(self, within_s: float = 12.0) -> bool:
        return False


async def wait_for(predicate: Any, seconds: float = 3.0) -> None:
    """The pack is read in a thread on a real timer: wait in real time."""
    import asyncio

    end = time.monotonic() + seconds
    while not predicate():
        assert time.monotonic() < end, "condition not reached"
        await asyncio.sleep(0.01)


async def test_an_empty_pack_switches_the_motors_off_and_says_so(make_controller, make_ctx, tmp_path: Path) -> None:
    link = PackLink(7.9, 5.3, 5.2)
    ctx = make_ctx(**{**REAL_BASE, "pack_check_seconds": 0.01})
    ctx.extras["motor_pack_file"] = str(tmp_path / "motor_pack.json")
    ctx.settings.set(ARMED_KEY, True)
    c = await make_controller(ctx, link_factory=lambda port: link)
    await wait_for(lambda: (c.status()["pack"] or {}).get("level") == "empty")
    await wait_for(lambda: SAY["empty"] in ctx.audio.spoken)
    assert ctx.settings.get(ARMED_KEY) is False and c.status()["armed"] is False
    assert c.status()["pack"]["volts"] == 5.2
    assert json.loads((tmp_path / "motor_pack.json").read_text())["volts"] == 5.2


async def test_no_pack_watch_without_the_real_base(make_controller, make_ctx) -> None:
    c = await make_controller(make_ctx())
    assert c.status()["pack"] is None
    link = PackLink(7.9)
    d = await make_controller(make_ctx(**{**REAL_BASE, "pack_check_seconds": 0}), link_factory=lambda port: link)
    assert d.status()["pack"] is None  # switched off in the settings


def test_the_settings_card_shows_a_low_or_empty_pack_on_the_motors_row() -> None:
    from littlebot.screens.cards.settings import SettingsCard

    class Link:
        ctx = None

        def __getattr__(self, name: str) -> Any:
            raise AttributeError(name)

    card = SettingsCard.__new__(SettingsCard)  # only the row words are wanted here
    card.values, card.pack, card.confirm = {ARMED_KEY: False}, None, None
    assert SettingsCard._row_words(card, "motors")[1] == "Off: the head and arms keep still"
    card.pack = {"volts": 5.24, "level": "empty"}
    assert SettingsCard._row_words(card, "motors")[1] == "Batteries empty (5.2 V): charge the AAs"
    card.pack = {"volts": 6.41, "level": "low"}
    card.values[ARMED_KEY] = True
    assert SettingsCard._row_words(card, "motors")[1] == "Batteries low (6.4 V). Armed"
