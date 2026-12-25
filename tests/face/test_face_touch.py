"""Touching LittleBot's face: a giggle, a wink, tickling, stroking, and eyes that follow a finger."""

from __future__ import annotations

import math
import threading
import time

import pytest

pygame = pytest.importorskip("pygame")

from littlebot.core.interfaces import EXPRESSIONS, FACE_ANIMATIONS, SOUND_NAMES  # noqa: E402
from littlebot.core.runtime import AsyncRuntime  # noqa: E402
from littlebot.face import display as D  # noqa: E402
from littlebot.face import touch as T  # noqa: E402
from littlebot.face.animator import FaceAnimator  # noqa: E402
from littlebot.face.controller import FaceController  # noqa: E402
from littlebot.face.frame import face_size  # noqa: E402
from littlebot.testing import FakeAudio, make_test_context  # noqa: E402

CHEEK = (0.5, 0.85)  # between the eyes and below them: on neither


def test_a_tap_giggles_and_one_right_after_it_only_draws_the_eyes():
    t = T.Touch()
    assert t.tap(*CHEEK, 10.0) is T.GIGGLE
    assert t.tap(*CHEEK, 10.8) is None  # still giggling
    assert t.tap(*CHEEK, 20.0) is T.GIGGLE


def test_a_poked_eye_winks():
    for eye in T.EYES:
        assert T.Touch().tap(*eye, 1.0) is T.WINK
    assert T.Touch().tap(0.5, 0.45, 1.0) is T.GIGGLE  # between them


def test_tapping_on_and_on_is_tickling_and_ends_in_confetti():
    t = T.Touch()
    got = []
    for i in range(60):  # a child drumming on the face, three times a second, for 20 s
        r = t.tap(*CHEEK, 5.0 + i / 3)
        if r is not None:
            got.append((round(i / 3, 1), r.name))
    names = [n for _, n in got]
    assert names[0] == "tap" and names[1] == "tickled" and "confetti" in names[:4], got
    assert names.count("confetti") == 1  # a treat, not a machine for confetti
    assert all(b - a >= T.GIGGLE_EVERY - 0.1 for (a, _), (b, _) in zip(got, got[1:])), got


def test_calm_taps_are_not_tickling():
    t = T.Touch()
    assert [t.tap(*CHEEK, 10.0 + 3 * i).name for i in range(6)] == ["tap"] * 6


def _stroke(t: T.Touch, times: int, start: float = 50.0, across: float = 0.2) -> list[T.Reaction]:
    """A hand going to and fro over the face, ``across`` of its width each way."""
    t.press(0.4, 0.5)
    out = []
    for i in range(int(times * 20)):
        p = i / 20
        x = 0.4 + across * (1 - abs(1 - (p % 2)))
        r = t.move(x, 0.5 + 0.01 * math.sin(i), start + i * 0.02)
        if r is not None:
            out.append(r)
    t.lift()
    return out


def test_stroking_to_and_fro_makes_it_happy_and_a_swipe_doesnt():
    assert _stroke(T.Touch(), 6) == [T.STROKED]
    t = T.Touch()
    t.press(0.05, 0.5)
    assert all(t.move(0.05 + i * 0.02, 0.5, i * 0.02) is None for i in range(45))  # one swipe right across
    t.lift()
    assert _stroke(T.Touch(), 30, across=0.02) == []  # a finger that rests and trembles
    up_down = T.Touch()
    up_down.press(0.5, 0.2)
    assert [r for i in range(200) if (r := up_down.move(0.5, 0.2 + 0.5 * (1 - abs(1 - (i / 20 % 2))), i * 0.02))]


def test_hearts_have_their_pauses():
    t = T.Touch()
    got = len(_stroke(t, 40))  # 16 s of it
    assert 3 <= got <= 1 + 16 / T.STROKE_EVERY


def test_moves_without_a_touch_on_the_face_are_nobodys():
    t = T.Touch()
    assert not t.sliding and t.move(0.5, 0.5, 1.0) is None and not t.sliding
    t.press(0.5, 0.5)
    assert t.sliding
    t.lift()
    assert not t.sliding


def test_every_reaction_can_be_done():
    for r in (T.GIGGLE, T.WINK, T.TICKLED, T.CONFETTI, T.STROKED):
        assert r.expression in EXPRESSIONS and r.sound in SOUND_NAMES and 0 < r.volume <= 1
        assert r.animation is None or r.animation in FACE_ANIMATIONS


def test_the_eyes_are_where_they_are_drawn():
    w, h = face_size(1024, 600)
    a = FaceAnimator(width=w, height=h, seed=1)
    a.next_blink = 1e9
    a.look_at(0.5, 0.5, hold=10)
    for _ in range(40):
        a.update(0.05)
    for (x, y), eye in zip(T.EYES, a.frame().eyes):
        assert abs(eye.cx / w - x) < 0.03 and abs(eye.cy / h - y) < 0.05
        assert abs(eye.w / w / 2 - T.EYE_HALF[0]) < 0.03 and abs(eye.h / h / 2 - T.EYE_HALF[1]) < 0.04


# ------------------------------------------------------------------ on the robot's screen
class _Robot:
    def __init__(self, ctx, runtime) -> None:
        self.ctx, self.runtime = ctx, runtime
        self.shutdown_event = threading.Event()

    def status(self):
        return {"name": "LittleBot", "state": self.ctx.state.snapshot()}


@pytest.fixture
def window():
    from littlebot.screens.service import ScreenService

    rt = AsyncRuntime("touch-test")
    rt.start()
    ctx = make_test_context(fakes=False, display={"headless": False, "show_sim_panel": False, "scale": 1.5})
    ctx.runtime = rt
    ctx.face = FaceController(ctx, seed=2)
    ctx.audio = FakeAudio(ctx.bus)
    ctx.screens = ScreenService(ctx)
    loop = D.DisplayLoop(_Robot(ctx, rt), max_frames=2)
    loop.open()
    loop.touch_bounce_s = 0.0  # lifts at once
    yield loop, ctx
    loop.close()
    ctx.screens.detach()
    ctx.face.stop_ticker()
    rt.stop()
    ctx.db.close()


def _wait(cond, seconds=2.0):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if cond():
            return True
        time.sleep(0.02)
    return cond()


def _post(loop, kind, nx, ny):
    r = loop.face_rect
    pos = (r.x + int(nx * r.w), r.y + int(ny * r.h))
    if kind == "down":
        pygame.event.post(pygame.event.Event(pygame.MOUSEBUTTONDOWN, pos=pos, button=1))
    elif kind == "move":
        pygame.event.post(pygame.event.Event(pygame.MOUSEMOTION, pos=pos, rel=(0, 0), buttons=(1, 0, 0)))
    else:
        pygame.event.post(pygame.event.Event(pygame.MOUSEBUTTONUP, pos=pos, button=1))
    loop._handle_events()


def _looks_at(ctx, x, y):
    ctx.face.update(0.001)  # (what was asked of it is done with the next frame)
    ex = ctx.face.animator._explicit  # noqa: SLF001
    return ex is not None and abs((ex[0] + 1) / 2 - x) < 0.02 and abs((ex[1] + 1) / 2 - y) < 0.02


def test_the_eyes_follow_a_finger_over_the_face_until_it_lifts(window):
    loop, ctx = window
    _post(loop, "down", 0.5, 0.8)
    assert _looks_at(ctx, 0.5, 0.8)
    for x in (0.45, 0.35, 0.25):
        _post(loop, "move", x, 0.7)
        assert _looks_at(ctx, x, 0.7), x
    _post(loop, "up", 0.25, 0.7)
    _post(loop, "move", 0.8, 0.2)  # (a finger that is no longer there)
    assert _looks_at(ctx, 0.25, 0.7)
    assert _wait(lambda: ctx.audio.sounds == [D.TAP_REACTION_SOUND])  # one touch, one giggle


def test_stroking_the_face_gives_hearts(window):
    loop, ctx = window
    _post(loop, "down", 0.5, 0.8)
    for i in range(1, 60):
        _post(loop, "move", 0.5 + 0.2 * math.sin(i / 4), 0.8)
    st = ctx.face.status()
    assert st["expression"] == "affectionate" and "hearts" in st["animations"]
    assert _wait(lambda: ctx.audio.sounds == [D.TAP_REACTION_SOUND, "sparkle"])


def test_a_poked_eye_winks_on_the_screen(window):
    loop, ctx = window
    _post(loop, "down", *T.EYES[1])
    assert ctx.face.status()["expression"] == "playful"


def test_a_finger_on_a_card_is_the_cards(window):
    loop, ctx = window
    ctx.runtime.submit(ctx.screens.show({"card": "note", "title": "Hello", "text": "You there"})).result(5)
    assert _wait(lambda: ctx.screens.active)
    before = ctx.face.status()["expression"]
    _post(loop, "down", 0.6, 0.6)
    for i in range(1, 40):
        _post(loop, "move", 0.6 + 0.2 * math.sin(i / 4), 0.6)
    assert not loop.touch.sliding and ctx.face.status()["expression"] == before and not ctx.audio.sounds


def test_a_parent_can_switch_it_off(window, monkeypatch):
    loop, ctx = window
    monkeypatch.setattr(ctx.config.display, "tap_reaction", False)
    _post(loop, "down", 0.5, 0.8)
    for i in range(1, 40):
        _post(loop, "move", 0.5 + 0.2 * math.sin(i / 4), 0.8)
    assert ctx.face.status()["expression"] == "neutral" and not ctx.audio.sounds


def test_drumming_on_the_face_tickles_it_and_never_opens_a_card(window):
    """Two quick taps are "today at a glance"; a baby drums on the face with both hands."""
    loop, ctx = window
    seen = set()
    for _ in range(8):
        _post(loop, "down", 0.5, 0.8)
        time.sleep(0.03)
        _post(loop, "up", 0.5, 0.8)
        assert not loop.check_double_tap(time.monotonic())
        time.sleep(0.2)
        assert not loop.check_double_tap(time.monotonic())
        ctx.face.update(0.02)
        seen.add(ctx.face.status()["expression"])
    assert not loop.check_double_tap(time.monotonic() + 1) and not ctx.screens.active
    assert seen >= {"happy"} and seen & {"excited", "celebrating"}, seen


def test_a_slide_right_after_a_double_tap_is_no_glance(window):
    loop, ctx = window
    for _ in range(2):
        _post(loop, "down", 0.5, 0.8)
        _post(loop, "up", 0.5, 0.8)
    _post(loop, "down", 0.5, 0.8)
    _post(loop, "move", 0.3, 0.8)
    assert not loop.check_double_tap(time.monotonic() + 1)
    _post(loop, "up", 0.3, 0.8)
    assert not loop.check_double_tap(time.monotonic() + 1) and not ctx.screens.active
