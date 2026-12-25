"""The Aosu door camera by voice: "show me the front door", "switch to the doorbell camera", "close the door camera".

The tools only check and answer; the view opens once the answer is said (littlebot/skills/takeover.py,
``takeover=False``: it takes the screen, never LittleBot's speaker, so the voice chat carries on and "close the door
camera" or "stop" still works). Opening takes a few seconds (the phone with the Aosu app opens the live view and is
mirrored, littlebot/doorcam); what went wrong is said afterwards ("the phone is locked"). The service is
``ctx.doorcam``. Hidden while the parent's switch is off or no phone is paired.
"""

from __future__ import annotations

from typing import Any

from littlebot.skills import takeover
from littlebot.skills.base import STR, Skill, ToolSpec, err, ok, tool

LABEL = "doorcam "

REFUSED = {
    "disabled": "say the door camera is switched off on the dashboard (Assistant page, Door camera).",
    "mirror_off": "say phone mirroring is switched off on the dashboard, and the door camera needs it.",
    "not_installed": "say the door camera isn't set up on LittleBot yet; the dashboard says how (Assistant page, "
                     "Door camera).",
    "not_paired": "say the phone with the Aosu app has to be paired once on the dashboard first (Assistant page, "
                  "Phone mirroring).",
    "unavailable": "say LittleBot can't show the door camera.",
    "not_ready": "say LittleBot has a problem right now, so the camera can't open.",
}


class DoorCamera(Skill):
    name = "doorcam"

    def _svc(self) -> Any:
        return getattr(self.ctx, "doorcam", None)

    def available(self) -> bool:
        svc = self._svc()
        try:
            return svc is not None and bool(svc.offered())
        except Exception:  # noqa: BLE001
            return False

    def tools(self) -> list[ToolSpec]:
        return [
            tool("show_door_camera", "Show the Aosu doorbell or door camera's live video full screen on LittleBot's "
                 "screen (the phone with the Aosu app opens it, a few seconds). When someone asks to see the door, the "
                 "front door, the porch, the doorbell camera or another Aosu camera, or who is at the door right now. "
                 "Say what the result says.",
                 {"camera": {**STR, "description": "the camera's name, only if they named one (\"front door\", "
                                                   "\"backyard\")"}}),
            tool("close_door_camera", "Close the door camera; LittleBot's face comes back. When they say stop, close "
                 "the camera, or that's enough while the door camera shows."),
        ]

    def prompt_note(self) -> str:
        return ("Door camera: when someone wants to see the door, the doorbell camera, the front door or who is at "
                "the door now (also right after a door alert), call show_door_camera and say what its result says; "
                "close_door_camera when they want it off. A door alert may open it by itself. Never offer it "
                "otherwise.")

    def context_note(self) -> str:
        svc = self._svc()
        try:
            st = svc.status() if svc is not None else {}
        except Exception:  # noqa: BLE001
            return ""
        if not st.get("active"):
            return ""
        what = f"the {st.get('camera_now')} camera" if st.get("camera_now") else "the Aosu app"
        if st.get("state") == "opening":
            return f"Door camera: {what} is coming up on your screen."
        return f"Door camera: {what} is on your screen (close_door_camera closes it)."

    def hearing_words(self) -> list[str]:
        """"Aosu" and the parent's camera name for speech-to-text ("show the Front Porch camera")."""
        svc = self._svc()
        try:
            camera = str(svc.status().get("camera") or "") if svc is not None else ""
        except Exception:  # noqa: BLE001
            camera = ""
        return ["Aosu", *([camera] if camera else [])]

    async def run(self, name: str, args: dict[str, Any]) -> str:
        svc = self._svc()
        if svc is None:
            return err("LittleBot can't show the door camera; say so")
        if name == "close_door_camera":
            dropped = takeover.drop(self.ctx, LABEL)
            closed = await svc.close("asked in the voice chat")
            if closed or dropped:
                return ok("closed; your face is back on the screen. Say so in a few words.")
            return ok("the door camera wasn't showing; say so.")
        if name != "show_door_camera":
            return err(f"doorcam has no tool called {str(name)[:40]}")
        why = svc.check()
        if why is not None:
            return err(REFUSED.get(why, "say the door camera couldn't open."))
        wanted = " ".join(str((args or {}).get("camera") or "").split())[:40]
        st = svc.status()
        if st.get("active") and (not wanted or wanted.lower() == str(st.get("camera_now") or "").lower()):
            svc.keep_open("voice")
            return ok("the door camera is on the screen already; say so.")

        async def start() -> bool:
            res = await svc.show(wanted or None, source="voice")
            if not res.get("ok"):
                self.announce(_spoken_failure(res), kind="doorcam")
                return False
            if wanted and res.get("opened") not in ("camera", "as_it_was"):
                self.announce(f"I opened the Aosu app, but I couldn't find the {wanted} camera in it.",
                              kind="doorcam")
            return True

        takeover.offer(self.ctx, f"{LABEL}{wanted.lower()}", start, takeover=False)
        return ok("say the door camera is coming up on your screen in a few seconds. To close it they say close "
                  "the door camera.")


def _spoken_failure(res: dict[str, Any]) -> str:
    code = res.get("error")
    if code == "locked":
        return "The phone with the Aosu app is locked, so I can't open the door camera on it."
    if code == "no_phone":
        return ("I couldn't reach the phone with the Aosu app. Wireless debugging has to be on, on the same Wi-Fi, "
                "then ask again.")
    if code == "no_app":
        return "The Aosu app isn't on that phone, so I can't show the door camera."
    if code == "busy":
        return "My screen is busy right now, so I can't show the door camera."
    return "The door camera didn't open."


__all__ = ["DoorCamera"]
