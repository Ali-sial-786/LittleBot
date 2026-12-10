"""LittleBot's own screen for the dashboard (littlebot/face/screencast.py): pictures only while someone watches."""

from __future__ import annotations

import threading

import pytest
from face_stubs import StubRobot

from littlebot.face import display as D
from littlebot.face import screencast as sc
from littlebot.face.controller import FaceController
from littlebot.face.screencast import ScreenCast, get_screencast
from littlebot.testing import make_test_context

pygame = pytest.importorskip("pygame")


class Clock:
    def __init__(self) -> None:
        self.t = 100.0

    def __call__(self) -> float:
        return self.t


def surface(color=(200, 220, 255)):
    pygame.init()
    s = pygame.Surface((1024, 600))
    s.fill(color)
    return s


def test_no_picture_is_made_while_nobody_watches():
    clock = Clock()
    cast = ScreenCast(now=clock)
    assert not cast.wanted and not cast.offer(pygame, surface())
    assert cast.frame(0, timeout=0.0) == (None, 0)  # asking makes it wanted
    assert cast.wanted and cast.offer(pygame, surface())
    jpeg, seq = cast.frame(0, timeout=0.0)
    assert seq == 1 and jpeg[:3] == b"\xff\xd8\xff" and cast.size == (1024, 600)
    assert cast.status()["watching"] and cast.status()["frame_kb"] > 0
    clock.t += sc.WANTED_S + 0.1  # the page went away
    assert not cast.wanted and not cast.offer(pygame, surface((0, 0, 0)))


def test_at_most_a_few_a_second_and_a_still_screen_sends_nothing_new():
    clock = Clock()
    cast = ScreenCast(now=clock)
    cast.want()
    assert cast.offer(pygame, surface())
    clock.t += 0.05
    assert not cast.offer(pygame, surface((9, 9, 9)))  # too soon after the last one
    clock.t += 0.2
    assert cast.offer(pygame, surface((9, 9, 9)))
    clock.t += 0.2
    assert not cast.offer(pygame, surface((9, 9, 9)))  # the same picture
    assert cast.frame(2, timeout=0.0) == (None, 2)  # nothing newer than what the page has
    cast.want()
    clock.t += sc.STILL_S
    assert cast.offer(pygame, surface((9, 9, 9)))  # ... but once a second, so the page sees it is live
    assert cast.frame(2, timeout=0.0)[1] == 3
    assert cast.frame(99, timeout=0.0)[1] == 3  # a number from before a restart: the newest picture


def test_a_waiting_page_gets_the_next_picture_as_it_is_drawn():
    cast = ScreenCast()
    got: list = []
    t = threading.Thread(target=lambda: got.append(cast.frame(0, timeout=3.0)))
    t.start()
    for _ in range(200):
        if cast.wanted:
            break
        threading.Event().wait(0.01)
    assert cast.offer(pygame, surface())
    t.join(3)
    assert got and got[0][1] == 1 and got[0][0][:3] == b"\xff\xd8\xff"


def test_a_screen_that_is_off_answers_at_once():
    cast = ScreenCast()
    cast.set_dark(True)
    assert cast.frame(0, timeout=5.0) == (None, 0) and cast.status()["dark"]


def test_the_display_loop_offers_its_frames_while_watched():
    ctx = make_test_context(fakes=False, display={"headless": False, "show_sim_panel": False, "scale": 1.0})
    ctx.face = FaceController(ctx, seed=2)
    robot = StubRobot(ctx, None)
    ctx.config.display.show_sim_panel = True  # a desk window: the simulator's panel beside the screen
    loop = D.DisplayLoop(robot, max_frames=3)
    loop.open()
    try:
        cast = get_screencast(ctx)
        assert loop.run() == "max_frames"
        assert not cast.wanted and cast.status()["frame_kb"] == 0  # nobody was watching: nothing was made
        cast.want()
        loop.max_frames = loop.frames + 3
        assert loop.run() == "max_frames"
        jpeg, seq = cast.frame(0, timeout=0.0)
        assert seq >= 1 and jpeg[:3] == b"\xff\xd8\xff"
        assert cast.size == loop.face_rect.size != loop.window.get_size()  # the robot's screen, not the panel
    finally:
        loop.close()
        ctx.face.stop_ticker()
        ctx.db.close()
