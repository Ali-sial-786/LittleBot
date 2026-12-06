"""scripts/check_traffic.py: prints which service answered and the times; never a key or a saved address."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent / "info"))
from traffic_fakes import (  # noqa: E402
    GOOGLE_BAD_KEY, HOME_ADDRESS, TOMTOM_HOST, WORK_ADDRESS, FakeRoads, assert_nothing_private, traffic_service,
)

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "check_traffic.py"


def _load():
    spec = importlib.util.spec_from_file_location("check_traffic", SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture
def online(ctx):
    ctx.privacy.set(cloud_enabled=True)
    return ctx


def _service(ctx, roads, **kw):
    svc = traffic_service(ctx, roads, **kw)
    svc.set_places({"home": HOME_ADDRESS, "work": WORK_ADDRESS})
    return svc


def test_prints_who_answered_and_the_times(online, capsys) -> None:
    roads = FakeRoads()
    svc = _service(online, roads, google=True, tomtom=True)
    assert _load().main(["work"], ctx=online, svc=svc) == 0
    out = capsys.readouterr().out
    assert "Google Maps answered in " in out and " ms." in out
    assert "Drive:       home to work" in out
    assert "Time now:    32 minutes" in out and "Usual time:  24 min (8 minutes more than usual)" in out
    assert "Distance:    21 km" in out and "Main road:   ON-403 E" in out
    assert 'LittleBot would say: "The drive to work takes about 32 minutes right now' in out
    assert_nothing_private(out)


def test_one_service_only_and_two_places(online, capsys) -> None:
    roads = FakeRoads()
    svc = _service(online, roads, google=True, tomtom=True)
    assert _load().main(["--provider", "tomtom", "work", "Pearson Airport"], ctx=online, svc=svc) == 0
    out = capsys.readouterr().out
    assert "TomTom answered" in out and "Drive:       work to Pearson Airport" in out and "Main road:   QEW" in out
    assert set(roads.hosts()) == {TOMTOM_HOST}
    assert_nothing_private(out)


def test_says_why_there_is_no_answer(online, capsys) -> None:
    mod = _load()
    svc = _service(online, FakeRoads())
    assert mod.main(["work"], ctx=online, svc=svc) == 2
    out = capsys.readouterr().out
    assert "No answer. no traffic service is set up on LittleBot yet" in out and "scripts/set_key.py tomtom" in out
    svc = _service(online, FakeRoads(google=GOOGLE_BAD_KEY), google=True)
    assert mod.main(["work"], ctx=online, svc=svc) == 1
    out = capsys.readouterr().out
    assert "No answer. Google Maps: the traffic service refused LittleBot's key" in out and "result: auth" in out
    assert_nothing_private(out)
    online.privacy.set(cloud_enabled=False)
    roads = FakeRoads()
    svc = _service(online, roads, google=True)
    assert mod.main(["work"], ctx=online, svc=svc) == 2
    assert "cloud communication is off in Privacy" in capsys.readouterr().out and roads.requests == []


def test_status_shows_names_only(online, capsys) -> None:
    roads = FakeRoads()
    svc = _service(online, roads, tomtom=True)
    assert _load().main(["--status"], ctx=online, svc=svc) == 0
    out = capsys.readouterr().out
    assert "Google Maps  no key" in out and "TomTom       key set, asked first" in out
    assert "Saved places: home, work" in out and roads.requests == []
    assert_nothing_private(out)
