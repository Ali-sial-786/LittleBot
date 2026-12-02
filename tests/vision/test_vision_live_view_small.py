"""Live view Data saver (a phone away from home, docs/REMOTE.md): a viewer asking for ``small`` gets its own 640 px
copy at up to LIVE_VIEW_SMALL_FPS, made only while such a viewer watches, next to the full picture for the others."""

from __future__ import annotations

import asyncio

import numpy as np
import pytest

from littlebot.core.clock import ManualClock
from littlebot.testing import make_test_context
from littlebot.vision import service as vs
from littlebot.vision.camera import MockCamera
from littlebot.vision.imaging import get_cv2
from littlebot.vision.service import VisionService

pytestmark = pytest.mark.skipif(get_cv2() is None, reason="OpenCV needed to encode JPEG")

FULL = "viewer-full-0001"
SMALL = "viewer-small-002"


@pytest.fixture
def ctx():
    c = make_test_context()
    yield c
    c.db.close()


async def started(ctx, clock=None):
    clock = clock or ManualClock(100.0)
    cam = MockCamera(1280, 720, face=(0.5, 0.5, 0.3))  # narrower than the full live view, wider than Data saver
    svc = VisionService(ctx, camera_factory=lambda kind: cam, clock=clock.now)
    await svc.start(run_thread=False)
    svc.process_once(clock.now())
    return svc, clock


def width(data: bytes) -> int:
    cv2 = get_cv2()
    img = cv2.imdecode(np.frombuffer(data, dtype=np.uint8), cv2.IMREAD_COLOR)
    assert img is not None
    return int(img.shape[1])


async def ask(svc, clock, viewer: str, *, small: bool, after: int = 0, dt: float = 1 / 30,
              cycles: int = 60) -> tuple[bytes, int]:
    task = asyncio.create_task(svc.live_view_frame(viewer, after=after, label="test", timeout=5.0, small=small))
    for _ in range(cycles):
        await asyncio.sleep(0)
        if task.done():
            break
        clock.advance(dt)
        svc.process_once(clock.now())
        await asyncio.sleep(0)
        if task.done():
            break
    return await task


async def test_small_viewer_gets_the_640_px_copy_and_the_full_one_is_not_made(ctx):
    svc, clock = await started(ctx)
    jpeg, seq = await ask(svc, clock, SMALL, small=True)
    assert width(jpeg) == vs.LIVE_VIEW_SMALL_WIDTH == 640 and seq >= 1
    assert svc._view_frame is None  # nobody wants the full picture: it isn't encoded
    live = svc.status()["live_view"]
    assert live["small_viewers"] == 1 and live["small_width"] == 640 and live["small_max_fps"] == vs.LIVE_VIEW_SMALL_FPS
    await svc.stop()


async def test_full_and_small_viewers_each_get_their_own_size(ctx):
    svc, clock = await started(ctx)
    full, s1 = await ask(svc, clock, FULL, small=False)
    small, s2 = await ask(svc, clock, SMALL, small=True)
    assert width(full) == 1280 and width(small) == 640
    full2, s3 = await ask(svc, clock, FULL, small=False, after=s1)
    assert width(full2) == 1280 and s3 > s1
    assert svc.status()["live_view"]["viewers"] == 2
    await svc.stop()


async def test_small_frames_come_at_most_ten_a_second(ctx):
    svc, clock = await started(ctx)
    seq = 0
    got = 0
    start = clock.now()
    while clock.now() - start < 2.0:  # 2 s of 30 fps camera reads
        _jpeg, seq = await ask(svc, clock, SMALL, small=True, after=seq)
        got += 1
    assert got <= 2 * vs.LIVE_VIEW_SMALL_FPS + 2
    assert got >= 2 * vs.LIVE_VIEW_SMALL_FPS - 4
    await svc.stop()


async def test_a_viewer_can_switch_data_saver_off(ctx):
    svc, clock = await started(ctx)
    jpeg, seq = await ask(svc, clock, FULL, small=True)
    assert width(jpeg) == 640
    jpeg, seq2 = await ask(svc, clock, FULL, small=False, after=seq)
    assert width(jpeg) == 1280 and seq2 > seq
    assert svc.status()["live_view"]["small_viewers"] == 0
    await svc.stop()


async def test_leaving_drops_both_copies(ctx):
    svc, clock = await started(ctx)
    await ask(svc, clock, FULL, small=False)
    await ask(svc, clock, SMALL, small=True)
    svc.stop_live_view(FULL)
    svc.stop_live_view(SMALL)
    assert svc._view_frame is None and svc._view_small is None
    await svc.stop()
