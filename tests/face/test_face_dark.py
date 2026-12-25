"""The robot's screen in deep sleep (littlebot/face/dark.py): black, and a touch is told how to wake LittleBot."""

from __future__ import annotations

import threading

import pytest
from face_stubs import StubRobot

from littlebot.face import dark
from littlebot.testing import make_test_context

pygame = pytest.importorskip("pygame")


@pytest.fixture
def robot(monkeypatch):
    monkeypatch.setenv("SDL_VIDEODRIVER", "dummy")
    ctx = make_test_context(display={"width": 1024, "height": 600, "fullscreen": False})
    yield StubRobot(ctx)
    ctx.db.close()
    pygame.display.quit()


def brightest(surface) -> int:
    return max(max(surface.get_at((x, y))[:3]) for x in range(0, 1024, 3) for y in range(200, 400, 3))


def test_black_and_a_touch_shows_the_words_for_a_moment(robot):
    now = [100.0]
    w = dark.DarkWindow(robot, clock=lambda: now[0])
    w.open()
    try:
        assert w.window.get_size() == (1024, 600) and brightest(w.window) == 0
        w.step()
        assert brightest(w.window) == 0
        pygame.event.post(pygame.event.Event(pygame.MOUSEBUTTONDOWN, pos=(5, 5), button=1))
        w.step()
        assert 100 < brightest(w.window) <= 160  # dim: it may be the middle of the night
        now[0] += dark.WORDS_S + 0.1
        w.step()
        assert brightest(w.window) == 0 and not robot.shutdown_event.is_set()
    finally:
        w.close()


def test_closing_the_window_ends_littlebot(robot):
    w = dark.DarkWindow(robot)
    w.open()
    try:
        pygame.event.post(pygame.event.Event(pygame.QUIT))
        w.step()
        assert robot.shutdown_event.is_set()
    finally:
        w.close()


def test_without_a_screen_it_waits_and_tries_again(robot, monkeypatch, caplog):
    """The screen gets its power from the USB sockets, which are off."""
    opened = []

    class Window:
        def __init__(self, _robot):
            opened.append(self)

        def open(self):
            if len(opened) < 3:
                raise pygame.error("no available video device")

        def run(self):
            robot.shutdown_event.set()

        def close(self): ...

    monkeypatch.setattr(dark, "DarkWindow", Window)
    monkeypatch.setattr(dark, "REOPEN_S", (0.01,))
    with caplog.at_level("INFO", logger="littlebot.face.dark"):
        dark.run_dark(robot)
    assert len(opened) == 3 and caplog.text.count("no screen in deep sleep") == 1


def test_it_ends_when_littlebot_wakes_up(robot):
    threading.Timer(0.2, robot.shutdown_event.set).start()
    dark.run_dark(robot)
    assert robot.shutdown_event.is_set()
