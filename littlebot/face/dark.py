"""The robot's screen in deep sleep (littlebot/app/deep_sleep.py): black, and still.

Often the screen is really off then: most 7" boards get their power through the USB cable of their touch, and the USB
sockets are off. Where it still has power, this window keeps the desktop from showing. The HDMI signal stays on: some
screens answer a missing one with a bright blue "No Signal" page (docs/POWER.md).

A touch doesn't wake LittleBot (only the dashboard does), but it is told how to, for a few seconds.
"""

from __future__ import annotations

import logging
import time
from typing import Any, Callable

from littlebot.face.display import REOPEN_S, init_video

log = logging.getLogger("littlebot.face.dark")

WORDS = ("I'm in deep sleep.", "You can wake me up on the dashboard.")
WORDS_S = 6.0  # they stay this long after a touch
WORDS_INK = (120, 124, 150)
EVERY_S = 0.5  # the window looks for a touch this often


def run_dark(robot: Any) -> None:
    """Blocks the main thread until LittleBot ends or wakes up. Without a screen it only waits."""
    tries = 0
    while not robot.shutdown_event.is_set():
        window = DarkWindow(robot)
        try:
            window.open()
            log.debug("the screen is black")
            window.run()
            return
        except Exception as e:  # noqa: BLE001 - no screen (its power is off), or the desktop went away
            log.log(logging.INFO if tries == 0 else logging.DEBUG, "no screen in deep sleep (%s: %s)",
                    type(e).__name__, e)
        finally:
            window.close()
        robot.shutdown_event.wait(REOPEN_S[min(tries, len(REOPEN_S) - 1)])
        tries += 1


class DarkWindow:
    def __init__(self, robot: Any, *, clock: Callable[[], float] = time.monotonic) -> None:
        self.robot = robot
        self.cfg = robot.ctx.config.display
        self._clock = clock
        self._until = 0.0  # the words show until then
        self._drawn = False  # they are on the screen now
        self._pg: Any = None
        self.window: Any = None

    def open(self) -> None:
        import pygame

        self._pg = pygame
        init_video(pygame, self.cfg.video_driver)
        pygame.font.init()
        pygame.display.set_caption(str(self.robot.ctx.config.robot_name))
        if self.cfg.fullscreen:
            self.window = pygame.display.set_mode((0, 0), pygame.FULLSCREEN)
        else:
            scale = max(0.25, float(self.cfg.scale))
            self.window = pygame.display.set_mode((round(self.cfg.width * scale), round(self.cfg.height * scale)))
        if self.cfg.hide_cursor:
            pygame.mouse.set_visible(False)
        self.draw()

    def run(self) -> None:
        while not self.robot.shutdown_event.wait(EVERY_S):
            self.step()

    def step(self) -> None:
        pg = self._pg
        for event in pg.event.get():
            if event.type == pg.QUIT:
                self.robot.request_shutdown("window closed")
            elif event.type in (pg.MOUSEBUTTONDOWN, pg.FINGERDOWN, pg.KEYDOWN):
                self._until = self._clock() + WORDS_S
        if self.words != self._drawn or pg.display.get_surface() is not self.window:
            self.window = pg.display.get_surface() or self.window
            self.draw()

    @property
    def words(self) -> bool:
        return self._clock() < self._until

    def draw(self) -> None:
        pg, window = self._pg, self.window
        window.fill((0, 0, 0))
        self._drawn = self.words
        if self._drawn:
            w, h = window.get_size()
            font = pg.font.Font(None, max(14, h // 13))
            y = h // 2 - font.get_linesize()
            for line in WORDS:
                text = font.render(line, True, WORDS_INK)
                window.blit(text, ((w - text.get_width()) // 2, y))
                y += round(font.get_linesize() * 1.3)
        pg.display.flip()

    def close(self) -> None:
        if self._pg is not None:
            try:
                self._pg.display.quit()
            except Exception:  # noqa: BLE001
                log.debug("display quit failed", exc_info=True)
