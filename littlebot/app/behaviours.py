"""Cross-module glue: how LittleBot reacts to what happens around it.

Keeps reactive rules in one place instead of scattering them through modules:

* RobotState changes        -> face state (listening / thinking / sleeping ...)
* person appears / leaves   -> curious/happy greeting glance, gaze tracking; the eyes look after somebody who goes
* a second person joins     -> a glance at them and a smile, then the eyes go back to the first
* detected faces            -> eyes follow the nearest face (if enabled)
* speech start / finish     -> speaking animation (handled by face) + state
* long idle                 -> sleepy, then SLEEPING; a person or parent wakes it, and so does somebody who was
  there all along and moves (told to sleep, or at night time, it sleeps on)
  (the shorter "dozing" look while nothing happens is the face's own: littlebot/face/doze.py)
* parent STOP               -> everything calms down
* the conversation          -> gaze, nods and small gestures: littlebot/motion/body.py
                               (``motion.body_language``; the face parts work without servos)
"""

from __future__ import annotations

import asyncio
import logging
import math
import time
from typing import Any

from littlebot.core.context import RobotContext
from littlebot.core.events import Event, Subscription, Topics
from littlebot.core.runtime import cancel_and_wait
from littlebot.core.state import FACE_STATE_FOR, RobotState

log = logging.getLogger("littlebot.behaviours")

IDLE_TIMEOUT = "idle timeout"  # why it fell asleep by itself (and not because somebody told it to)
MOVED = 0.15  # the tracked face this far (0..1 of the view) from where it was: somebody moved
MOVED_PICTURES = 3  # ... in this many pictures running: one wrong picture doesn't wake it at night
JOINED_AFTER_S = 10.0  # one more face than in this long: somebody joined (not one the camera missed for a moment)
SETTLED_S = 3.0  # people who come in together: the greeting is for all of them


class Behaviours:
    name = "behaviours"

    def __init__(self, ctx: RobotContext) -> None:
        self.ctx = ctx
        self._subs: list[Subscription] = []
        self._idle_task: asyncio.Task[Any] | None = None
        self._last_activity = time.monotonic()
        self._greeted_at = 0.0
        self._asleep_at: tuple[float, float] | None = None  # where the face was when LittleBot fell asleep
        self._moved = 0  # pictures running in which it was somewhere else
        self._faces_n = 0  # faces in the last picture
        self._many_at: dict[int, float] = {}  # this many faces -> when last seen
        self._first_at = 0.0  # when the first of them came
        self._known: list[tuple[float, float]] = []  # where those were that LittleBot has seen already
        self.body: Any = None
        if ctx.config.motion.body_language:
            from littlebot.motion.body import BodyLanguage

            self.body = BodyLanguage(ctx)

    async def start(self) -> None:
        bus = self.ctx.bus
        self._subs = [
            bus.subscribe(Topics.STATE_CHANGED, self._on_state),
            bus.subscribe(Topics.VISION_FACES, self._on_faces),
            bus.subscribe(Topics.VISION_PERSON_PRESENT, self._on_person_present),
            bus.subscribe(Topics.VISION_PERSON_LEFT, self._on_person_left),
            bus.subscribe("activity.*", self._touch),
            bus.subscribe("media.*", self._touch),
            bus.subscribe("screen.*", self._touch),  # info cards (a running timer keeps LittleBot awake)
            bus.subscribe("android.*", self._touch),  # Android being used (littlebot/android)
            bus.subscribe("calls.*", self._touch),  # WhatsApp open, a call on (littlebot/calls)
            bus.subscribe("assistant.asked", self._touch),  # talked to through the dashboard (assistant/service.py)
            bus.subscribe(Topics.AUDIO_UTTERANCE, self._touch),
            bus.subscribe(Topics.CAREGIVER_RESPONSE, self._touch),
        ]
        self._idle_task = asyncio.get_running_loop().create_task(self._idle_watch())
        face = self.ctx.face
        if face is not None:
            face.set_state(FACE_STATE_FOR[self.ctx.state.state])
        if self.body is not None:
            await self.body.start()

    async def stop(self) -> None:
        for s in self._subs:
            s.cancel()
        self._subs.clear()
        if self.body is not None:
            await self.body.stop()
        await cancel_and_wait(self._idle_task)

    # ---------------------------------------------------------------- events
    def _touch(self, _event: Event | None = None) -> None:
        self._last_activity = time.monotonic()

    def _on_state(self, event: Event) -> None:
        self._touch()
        face = self.ctx.face
        if face is None:
            return
        face.set_state(str(event.get("face_state", "idle")))
        new = event.get("new")
        if new == RobotState.SLEEPING.value:
            face.set_expression("sleepy")
        elif event.get("old") == RobotState.SLEEPING.value:
            face.open_eyes()
            face.set_expression("happy", hold=2.0)
            face.play_animation("bounce")

    def _asleep_faces(self, faces: list[Any]) -> None:
        """Asleep because nothing happened, with somebody there: when they move, LittleBot wakes up (nobody "arrives",
        they were there all along, so it slept on in front of them). Told to go to sleep, it sleeps on, and so it does
        at night time (littlebot/core/night.py), when somebody turns over in bed."""
        f = next((f for f in faces if f.get("primary")), None)
        if f is None:
            return
        pos = (float(f["gaze_x"]), float(f["gaze_y"]))
        if self._asleep_at is None:
            self._asleep_at, self._moved = pos, 0
        self._moved = self._moved + 1 if math.dist(pos, self._asleep_at) > MOVED else 0
        if (self._moved >= MOVED_PICTURES and self.ctx.state.snapshot().get("reason") == IDLE_TIMEOUT
                and not getattr(self.ctx.night, "active", False)):
            self.ctx.state.transition(RobotState.IDLE, "someone moved")

    def _on_faces(self, event: Event) -> None:
        face = self.ctx.face
        faces = event.get("faces") or []
        if self.ctx.state.is_(RobotState.SLEEPING):
            self._asleep_faces(faces)
            return
        self._asleep_at = None
        if face is None or not self.ctx.settings.get("vision.follow_faces", True):
            return
        if self.ctx.state.is_(RobotState.PLAYING_MEDIA):
            return
        self._joined(face, faces)
        if not faces:
            return
        # Vision marks the face it is tracking (stable across similar-sized faces, smoothed gaze);
        # fall back to the biggest (closest) box for producers that don't mark one.
        biggest = next((f for f in faces if f.get("primary")), None) or max(
            faces, key=lambda f: f.get("w", 0) * f.get("h", 0))
        # Tracking gaze is a "soft" gaze: explicit look_at() calls still win.
        tracker = getattr(face, "track_gaze", None)
        if callable(tracker):
            tracker(biggest["gaze_x"], biggest["gaze_y"])
        else:
            face.look_at(biggest["gaze_x"], biggest["gaze_y"], hold=0.5)

    def _joined(self, face: Any, faces: list[Any]) -> None:
        """Somebody else comes in while LittleBot looks at one person: a glance at them and a smile, then the eyes go
        back (they used to be ignored). Only when nothing else is going on."""
        now = time.monotonic()
        n, self._faces_n = min(len(faces), self._faces_n), len(faces)  # in two pictures running: not a false face
        spots = [(float(f.get("gaze_x", 0.5)), float(f.get("gaze_y", 0.5))) for f in faces]
        if n and now - self._many_at.get(1, -1e9) > JOINED_AFTER_S:
            self._first_at = now
        if (n >= 2 and now - self._many_at.get(n, -1e9) > JOINED_AFTER_S and now - self._first_at > SETTLED_S
                and self.ctx.state.is_(RobotState.IDLE) and _at_ease(face)):
            new = max(spots, key=lambda s: min((math.dist(s, k) for k in self._known), default=0.0))
            face.set_expression("happy", hold=1.8)
            if new != spots[0]:  # (the eyes are on the first already: somebody closer took over)
                face.look_at(new[0], new[1], hold=1.4)
        for k in range(1, n + 1):
            self._many_at[k] = now
        if spots and len(spots) <= max(1, n):
            self._known = spots

    def _on_person_present(self, event: Event) -> None:
        self._touch()
        face = self.ctx.face
        state = self.ctx.state
        if face is None:
            return
        if state.is_(RobotState.SLEEPING):
            state.transition(RobotState.IDLE, "person arrived")
            return
        if state.is_(RobotState.IDLE) and time.monotonic() - self._greeted_at > 20:
            self._greeted_at = time.monotonic()
            face.set_expression("happy", hold=2.5)
            if not _dozing(face):  # a dozing face wakes with its own little stretch, not a jump
                face.play_animation("bounce")

    def _on_person_left(self, _event: Event) -> None:
        face = self.ctx.face
        if face is not None and self.ctx.state.is_(RobotState.IDLE):
            if _dozing(face):  # someone leaving doesn't wake a dozing face
                face.clear_gaze()
            else:  # the eyes stay on the side where they went for a moment (the face's own: animator.py)
                face.set_expression("curious", hold=2.0)

    async def _idle_watch(self) -> None:
        """Get sleepy after a long quiet period (configurable, 0 disables)."""
        sleepy_shown = False
        while True:
            await asyncio.sleep(5)
            minutes = float(self.ctx.settings.get("system.sleep_after_idle_minutes", 10) or 0)
            if minutes <= 0 or not self.ctx.state.is_(RobotState.IDLE):
                sleepy_shown = False
                continue
            quiet = time.monotonic() - self._last_activity
            if quiet > minutes * 60:
                self.ctx.state.transition(RobotState.SLEEPING, IDLE_TIMEOUT)
                sleepy_shown = False
            elif quiet > minutes * 60 * 0.8 and not sleepy_shown and self.ctx.face is not None:
                if not _dozing(self.ctx.face):  # (a dozing face looks sleepy already)
                    self.ctx.face.set_expression("sleepy", hold=4.0)
                sleepy_shown = True


def _at_ease(face: Any) -> bool:
    """Nothing is going on (the real face knows: no conversation, card, game, sound, nothing on the screen) and the face
    is awake."""
    ease = getattr(face, "at_ease", None)
    return ease if isinstance(ease, bool) else not _dozing(face)


def _dozing(face: Any) -> bool:
    """True while the idle face dozes (littlebot/face/doze.py; fakes without it never doze)."""
    return getattr(face, "dozing", False) is True
