"""The AI choices the voices share (the Assistant page's "What the AI may know" card). API keys are never
returned - only has_*_key booleans.

The old push-to-talk voice's endpoints (its provider test, push-to-talk, providers list) were removed with it;
the AI voice is the assistant (littlebot/assistant, routes/assistant_routes.py)."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends

from littlebot.dashboard.deps import DashState, get_dash
from littlebot.dashboard.models import AISettingsBody
from littlebot.dashboard.scrub import scrub

router = APIRouter(prefix="/api/ai", tags=["ai"])

_KEYS = ("enabled", "max_words", "share_child_name")


def _view(dash: DashState) -> dict[str, Any]:
    ctx = dash.ctx
    public = ctx.config.public_dict()
    policy = ctx.age_policy()
    usage: dict[str, Any] = {}
    try:
        from littlebot.assistant.care import DailyCap  # noqa: PLC0415

        usage = DailyCap(ctx).snapshot()
    except Exception:  # noqa: BLE001
        usage = {}
    return scrub({
        "settings": {k: ctx.settings.get(f"ai.{k}") for k in _KEYS},
        "keys": {"has_anthropic_key": public["has_anthropic_key"], "has_openai_key": public["has_openai_key"]},
        "usage": usage,  # the AI voice's brain requests today and its daily cap (assistant.max_requests_per_day)
        "policy": {
            "age_months": policy.age_months,
            "min_age_months_for_cloud": policy.min_age_months_for_cloud_ai,
            "cloud_ai_age_ok": policy.cloud_ai_allowed(),
            "max_reply_words": policy.max_reply_words(int(ctx.settings.get("ai.max_words") or 30)),
        },
        "privacy": {"cloud_enabled": ctx.privacy.cloud_enabled, "offline_mode": ctx.config.is_offline},
    })


@router.get("")
async def ai_info(dash: DashState = Depends(get_dash)) -> dict[str, Any]:
    return _view(dash)


@router.put("/settings")
async def update_ai(body: AISettingsBody, dash: DashState = Depends(get_dash)) -> dict[str, Any]:
    ctx = dash.ctx
    if body.enabled and ctx.config.is_offline:
        raise PermissionError("Cloud AI is unavailable in offline mode.")
    for key, value in body.model_dump(exclude_unset=True).items():
        if value is not None:
            ctx.settings.set(f"ai.{key}", value, source="dashboard")  # KeyError (unknown key) -> 404
    return {"ok": True, **_view(dash)}
