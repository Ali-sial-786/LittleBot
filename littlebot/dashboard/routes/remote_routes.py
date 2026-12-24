"""The dashboard's Away from home card (docs/REMOTE.md): whether Tailscale passes the dashboard on, its address, and
Check now. Reading only: setting Tailscale up is scripts/setup_tailscale.sh's job (it needs the owner's sudo)."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Request

from littlebot.dashboard.deps import DashState, get_dash
from littlebot.dashboard.remote import via_tailscale

router = APIRouter(prefix="/api/remote", tags=["remote"])


def _view(dash: DashState, request: Request) -> dict[str, Any]:
    remote = dash.remote
    out = remote.info.public()
    out.update(mode=remote.mode, port=remote.port, here=via_tailscale(request, remote),
               every_seconds=remote.every, script="scripts/setup_tailscale.sh")
    return out


@router.get("")
async def remote_info(request: Request, dash: DashState = Depends(get_dash)) -> dict[str, Any]:
    return _view(dash, request)


@router.post("/check")
async def remote_check(request: Request, dash: DashState = Depends(get_dash)) -> dict[str, Any]:
    """Ask Tailscale again now (after running the setup script)."""
    await dash.remote.refresh()
    return _view(dash, request)
