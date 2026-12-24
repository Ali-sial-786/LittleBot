"""The Aosu door camera on LittleBot's screen: its live view, opened on the Android phone with the Aosu app, mirrored.

Aosu has no video stream LittleBot can read (no RTSP, ONVIF, API or Home Assistant integration), so the phone that
already gets Aosu's alerts opens the camera's live view (adb over Wi-Fi) and phone mirroring shows that phone's
screen (scrcpy). "Show me the front door", the dashboard's Show button, or by itself when the doorbell rings.

* ``service`` - DoorCameraService (``ctx.doorcam``): show, close, the gates, by itself on a door alert
* ``phone``   - the phone's side: reading its state, the fixed adb commands, finding the camera's name to tap

Triggers: the voice's tools ``show_door_camera`` / ``close_door_camera`` (littlebot/skills/doorcam.py), the dashboard
(littlebot/dashboard/routes/doorcam_routes.py) and ``doorbell.event`` (littlebot/skills/doorbell.py). Needs phone
mirroring (littlebot/mirror) with the phone paired. See docs/DOORBELL.md.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:  # pragma: no cover
    from littlebot.doorcam.service import DoorCameraService

__all__ = ["create_service"]


def create_service(ctx: Any) -> DoorCameraService:
    """Factory used by ``app/robot.py``."""
    from littlebot.doorcam.service import DoorCameraService  # noqa: PLC0415

    return DoorCameraService(ctx)
