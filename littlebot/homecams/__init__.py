"""Home cameras on LittleBot's screen, when someone asks ("show me the garage camera").

A camera that streams on the home network by itself (RTSP: the Eufy Outdoor Cam Pro with NAS (RTSP) switched on, and
most other IP cameras) is shown full screen by ffplay, the same view as the Nanit baby camera's. Nothing goes through
a cloud. The cameras and their stream passwords are in ``data/cameras.json`` (chmod 600), written by
``scripts/setup_camera.py``.

* ``service`` - HomeCamService (``ctx.homecams``): show, close, status, the cameras

Triggers: the voice's tools ``show_home_camera`` / ``close_home_camera`` (littlebot/skills/homecams.py), the screen's
settings (Apps tab) and the dashboard (littlebot/dashboard/routes/homecams_routes.py). See docs/HOME_CAMERAS.md.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:  # pragma: no cover
    from littlebot.homecams.service import HomeCamService

__all__ = ["create_service"]


def create_service(ctx: Any) -> HomeCamService:
    """Factory used by ``app/robot.py``."""
    from littlebot.homecams.service import HomeCamService  # noqa: PLC0415

    return HomeCamService(ctx)
