"""Home cameras by voice: "show me the garage camera", "what's happening outside?", "close the camera".

The same shape as the baby camera's tools (littlebot/skills/nanit.py): the tools only check and answer; the view opens
once the answer is said (littlebot/skills/takeover.py, ``takeover=False``: the camera takes the screen, never
LittleBot's speaker, so "close the camera" or "stop" still works). A picture that never comes is said afterwards.
The service is ``ctx.homecams`` (littlebot/homecams/service.py). Hidden until a camera is set up.
"""

from __future__ import annotations

from typing import Any

from littlebot.skills import takeover
from littlebot.skills.base import STR, Skill, ToolSpec, err, ok, tool

LABEL = "homecams "
STOPPED = "homecams.stopped"  # littlebot.homecams.service.STOPPED
NO_STREAM = "no_stream"  # littlebot.nanit.service.NO_STREAM

REFUSED = {
    "not_set_up": "say no home camera is set up on LittleBot yet; a grown-up sets one up on the robot (the dashboard's "
                  "Cameras card says how).",
    "no_cameras": "say no home camera is set up on LittleBot yet; a grown-up sets one up on the robot.",
    "disabled": "say the home cameras are switched off on the dashboard.",
    "unavailable": "say LittleBot can't show the home cameras.",
    "no_player": "say the video player isn't installed on LittleBot; the dashboard says how.",
    "not_ready": "say LittleBot has a problem right now, so the camera can't open.",
    "busy": "say the screen is busy with something more important right now.",
}


class HomeCameras(Skill):
    name = "homecams"

    def _svc(self) -> Any:
        return getattr(self.ctx, "homecams", None)

    def available(self) -> bool:
        svc = self._svc()
        try:
            return svc is not None and bool(svc.offered())
        except Exception:  # noqa: BLE001
            return False

    def _names(self) -> list[str]:
        svc = self._svc()
        try:
            return [c["name"] for c in (svc.cameras() if svc is not None else [])]
        except Exception:  # noqa: BLE001
            return []

    def tools(self) -> list[ToolSpec]:
        names = ", ".join(self._names()) or "none yet"
        return [
            tool("show_home_camera", "Show one of the home's security cameras (live, full screen on LittleBot's "
                 f"screen). The cameras: {names}. When someone asks to see that camera, the garage, outside, the "
                 "driveway or what's happening there. Not the doorbell (show_door_camera) and not the baby "
                 "(show_baby_camera). Say what the result says.",
                 {"camera": {**STR, "description": "the camera's name as they said it (garage, outdoor ...)"}}),
            tool("close_home_camera", "Close the home camera's picture; LittleBot's face comes back. When they say "
                 "stop, close the camera, or that's enough while it shows."),
        ]

    def prompt_note(self) -> str:
        names = ", ".join(self._names())
        return (f"Home cameras ({names}): when someone asks to see one (the garage, outside), call show_home_camera "
                "and say what its result says; close_home_camera when they want it off. You see nothing of the "
                "picture yourself: never describe it. Never offer it otherwise.")

    def context_note(self) -> str:
        svc = self._svc()
        try:
            st = svc.status() if svc is not None else {}
        except Exception:  # noqa: BLE001
            return ""
        if not st.get("active"):
            return ""
        if st.get("state") == "starting":
            return f"Home camera: the {st.get('camera')} camera is coming up on your screen."
        return f"Home camera: the {st.get('camera')} camera is on your screen (close_home_camera closes it)."

    def hearing_words(self) -> list[str]:
        return self._names()

    async def run(self, name: str, args: dict[str, Any]) -> str:
        svc = self._svc()
        if svc is None:
            return err("LittleBot can't show the home cameras; say so")
        if name == "close_home_camera":
            dropped = takeover.drop(self.ctx, LABEL)
            closed = await svc.close("asked in the voice chat")
            if closed or dropped:
                return ok("closed; your face is back on the screen. Say so in a few words.")
            return ok("no camera was showing; say so.")
        if name != "show_home_camera":
            return err(f"homecams has no tool called {str(name)[:40]}")
        why = svc.check()
        if why is not None:
            return err(REFUSED.get(why, "say the camera couldn't open."))
        cams = svc.cameras()
        if not cams:
            return err(REFUSED["no_cameras"])
        wanted = str((args or {}).get("camera") or "").strip()[:40]
        cam = svc.pick(wanted or None)
        if cam is None:
            names = ", ".join(c["name"] for c in cams)
            return err(f"there's no camera called {wanted!r}; the cameras are: {names}. Ask which one.")
        st = svc.status()
        if st.get("active") and st.get("camera") == cam["name"]:
            return ok(f"the {cam['name']} camera is on the screen already; say so.")

        async def start() -> bool:
            res = await svc.show(cam["name"], source="voice")
            if not res.get("ok"):
                self.announce(_spoken_failure(res, cam["name"]), kind="homecams")
                return False
            self._say_if_no_picture(cam["name"])
            return True

        takeover.offer(self.ctx, f"{LABEL}{cam['uid']}", start, takeover=False)
        other = [c["name"] for c in cams if c["uid"] != cam["uid"]]
        more = f" (there's also: {', '.join(other)})" if other else ""
        return ok(f"say the {cam['name']} camera is coming up on your screen now{more}. It can take a few seconds; "
                  "to close it they say close the camera.")

    def _say_if_no_picture(self, camera: str) -> None:
        """Once: if the view closes because no picture came, say why."""
        bus = self.ctx.bus
        holder: dict[str, Any] = {}

        def on_stopped(event: Any) -> None:
            sub = holder.pop("sub", None)
            if sub is not None:
                sub.cancel()
            data = getattr(event, "data", None) or {}
            if data.get("code") != NO_STREAM:
                return
            if "reached" in str(data.get("reason") or ""):
                self.announce(f"The {camera} camera didn't come up: I can't reach it on the network. Check that "
                              "it's plugged in and online in the Eufy app.", kind="homecams")
            else:
                self.announce(f"The {camera} camera didn't come up: it isn't sending its picture. Check that its "
                              "NAS (RTSP) streaming is still switched on in the Eufy app.", kind="homecams")

        holder["sub"] = bus.subscribe(STOPPED, on_stopped)


def _spoken_failure(res: dict[str, Any], camera: str) -> str:
    if res.get("error") == "busy":
        return f"My screen is busy right now, so I can't show the {camera} camera."
    return f"The {camera} camera didn't open."


__all__ = ["HomeCameras"]
