"""LittleBot's own screen as pictures for the dashboard ("see what it is showing while I talk to it").

The display's loop (littlebot/face/display.py) offers each frame it has just drawn; one is kept as a JPEG only
while a dashboard page is asking (``WANTED_S`` after its last request) and at most ``MAX_FPS`` a second, so a
screen nobody watches costs nothing. The page asks for the next picture after the one it has (``frame``), which
waits a moment for a new one: a still screen sends nothing.

Only what LittleBot draws itself is in it (the face, the cards, the games): a video, the browser or a mirrored
phone are other programs' windows on top of it. Nothing is written to disk; the one newest picture is in memory.
"""

from __future__ import annotations

import io
import threading
import time
from typing import Any, Callable

MAX_FPS = 6.0
WANTED_S = 4.0  # a page that stopped asking: no more pictures are made
STILL_S = 1.0  # a picture at least this often while watched (a still face still shows it is live)
JPEG_NAME = "screen.jpg"  # pygame picks the format by this name
KEY = "screencast"


class ScreenCast:
    def __init__(self, now: Callable[[], float] = time.monotonic) -> None:
        self._now = now
        self._cond = threading.Condition()
        self._jpeg: bytes | None = None
        self._seq = 0
        self._at = 0.0  # when the newest picture was made
        self._wanted_until = 0.0
        self._last_bytes = 0
        self.dark = False  # the robot's screen is switched off (asleep): there is nothing to show
        self.size: tuple[int, int] = (0, 0)
        self.encode_ms = 0.0

    # ------------------------------------------------------------ the display's thread
    @property
    def wanted(self) -> bool:
        return self._now() < self._wanted_until

    def offer(self, pg: Any, surface: Any) -> bool:
        """The frame just drawn. True when a picture was made of it (someone is watching, and it is time)."""
        now = self._now()
        if now >= self._wanted_until or now - self._at < 1.0 / MAX_FPS:
            return False
        t0 = time.perf_counter()
        buf = io.BytesIO()
        pg.image.save(surface, buf, JPEG_NAME)
        jpeg = buf.getvalue()
        self.encode_ms = (time.perf_counter() - t0) * 1000.0
        with self._cond:
            # a screen that hasn't changed makes the same bytes: no new picture (but one a second, to show it's live)
            if jpeg == self._jpeg and now - self._at < STILL_S:
                return False
            self._jpeg, self._seq, self._at, self.dark = jpeg, self._seq + 1, now, False
            self.size = tuple(surface.get_size())
            self._cond.notify_all()
        return True

    def set_dark(self, dark: bool) -> None:
        """The screen went off or came back (nothing is drawn while it is off)."""
        if dark == self.dark:
            return
        with self._cond:
            self.dark = dark
            self._cond.notify_all()

    # ------------------------------------------------------------ the dashboard's threads
    def want(self) -> None:
        self._wanted_until = self._now() + WANTED_S

    def frame(self, after: int = 0, timeout: float = 2.0) -> tuple[bytes | None, int]:
        """(the newest picture, its number) once there is one newer than ``after``; (None, the number it has)
        when ``timeout`` passes first (nothing changed) or the screen is off. Blocks: call it off the event loop."""
        self.want()
        deadline = time.monotonic() + max(0.0, timeout)
        with self._cond:
            while True:
                if after > self._seq:  # the robot restarted since the page's last picture
                    after = 0
                if self._jpeg is not None and self._seq > after:
                    return self._jpeg, self._seq
                left = deadline - time.monotonic()
                if left <= 0 or self.dark:
                    return None, self._seq
                self._cond.wait(min(left, 0.5))
                self.want()

    def status(self) -> dict[str, Any]:
        return {"watching": self.wanted, "dark": self.dark, "width": self.size[0], "height": self.size[1],
                "max_fps": MAX_FPS, "encode_ms": round(self.encode_ms, 1),
                "frame_kb": round(len(self._jpeg) / 1024, 1) if self._jpeg else 0}


def get_screencast(ctx: Any) -> ScreenCast:
    """The one ScreenCast of this robot (made on first use, by the display or the dashboard)."""
    extras = ctx.extras
    cast = extras.get(KEY)
    if not isinstance(cast, ScreenCast):
        cast = extras.setdefault(KEY, ScreenCast())
    return cast
