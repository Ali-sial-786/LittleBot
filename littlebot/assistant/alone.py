"""What LittleBot still does when its brain can't be reached: the internet is down, the key was refused, Claude is
overloaded.

It hears (Vosk, on the robot) and talks (its own voice) without the internet, but "set a timer for ten minutes" was
answered with "I'm offline right now" like everything else, though the timer, the clock, the volume and a sum need nobody.
Those requests, said plainly, are done here, with the tools the brain would have called and a sentence of LittleBot's own.
Only once the brain has failed: with it, it understands more, and says it better.

``answer`` matches with the hand-off rules (littlebot/chatgpt/quick.py) and the sums (spoken_sums.py); the timers that run
are read and stopped here. None: LittleBot can't do this one alone (``sorry`` says why, and once what it still can do).
"""

from __future__ import annotations

import json
import logging
import re
from typing import Any

from littlebot.assistant.spoken_sums import worked_out
from littlebot.chatgpt import quick

log = logging.getLogger("littlebot.assistant")

UNREACHED = frozenset({"network", "timeout", "offline"})  # (kinds of failure) nobody answered: most likely the internet
NO_INTERNET = "I can't reach the internet right now."
STILL_CAN = "I can still set timers, tell you the time and do sums."
_TIMERS = re.compile(r"\b(?:timers?|count ?downs?)\b", re.I)
_LEFT = re.compile(r"\b(?:left|remaining|to go|how (?:long|much|many)|check|status|what)\b", re.I)
_CANCEL = re.compile(r"\b(?:cancel|stop|end|clear|delete|remove|(?:turn|switch) off|get rid of)\b|\boff\b", re.I)
_DAY = re.compile(r"\b(?:day|date|today)\b", re.I)
_NOT_NOW = re.compile(r"\b(?:don'?t|do not|never|why|how do(?:es)?|what(?:'s| is) a)\b", re.I)


async def answer(text: str, box: Any, ctx: Any) -> str | None:
    """What LittleBot says once it has done what they asked by itself, or None. ``box``: the turn's RobotToolbox."""
    words = " ".join(str(text or "").replace("’", "'").split())
    if not words or len(words.split()) > quick.MAX_WORDS:
        return None
    try:
        said = _sum(words) or _timers(words, ctx)
        if said is None:
            asked = quick.match(words)
            said = await _do(asked, words, box) if asked is not None else None
    except Exception:  # noqa: BLE001 - then it says it can't, as it would have
        log.warning("assistant: a request LittleBot does by itself failed", exc_info=True)
        return None
    if said:
        log.info("assistant: the brain can't be reached; LittleBot did this one by itself")
    return said


def sorry(error: str, *, first: bool) -> str | None:
    """Why it can't, for a failure this module knows better than the usual sorry; ``first``: with what it still can do."""
    if error not in UNREACHED:
        return None
    return f"{NO_INTERNET} {STILL_CAN}" if first else NO_INTERNET


def _sum(words: str) -> str | None:
    worked = worked_out(words)
    return f"That's {worked.rsplit('=', 1)[1].strip()}." if worked else None


def _cards(ctx: Any) -> list[Any]:
    """The timer cards, on the screen or running behind it."""
    screens = getattr(ctx, "screens", None)
    if screens is None:
        return []
    cards = [getattr(screens, "current", None), *(getattr(screens, "behind", None) or ())]
    return [c for c in cards if c is not None and getattr(c, "kind", "") == "timer"]


def _timers(words: str, ctx: Any) -> str | None:
    """"How long is left on the timer?", "cancel the pasta timer". (Setting one: quick.match.)"""
    length = quick.duration_seconds(words)
    if not _TIMERS.search(words) or _NOT_NOW.search(words) or \
            (length is not None and not (_CANCEL.search(words) or _LEFT.search(words))):
        return None
    cards = _cards(ctx)
    running = [(c, t) for c in cards for t in c.status().get("timers") or []]
    named = [(c, t) for c, t in running if t.get("label") and str(t["label"]).lower() in words.lower()] or \
        [(c, t) for c, t in running if length is not None and t.get("total") == length] or running
    if _CANCEL.search(words):
        if not running:
            return "There's no timer running."
        for card, t in named:
            which = t.get("label") or f"{t.get('total')} seconds"
            ctx.screens.command("cancel", {"label": which} if named != running else {}, card=card)
        return "Okay, the timer is off." if len(named) == 1 else "Okay, the timers are off."
    if _LEFT.search(words):
        if not running:
            return "There's no timer running."
        return " ".join(_left(t) for _c, t in named)
    return None


def _left(t: dict[str, Any]) -> str:
    name = f"The {t['label']} timer" if t.get("label") else "The timer"
    if t.get("state") == "ringing":
        return f"{name} is done."
    left = quick._say_duration(max(1, int(t.get("left") or 0)))  # noqa: SLF001
    return f"{name} is paused, with {left} left." if t.get("state") == "paused" else f"{name} has {left} left."


async def _do(asked: quick.Asked, words: str, box: Any) -> str | None:
    if asked.what == "time":
        now = json.loads(await box.run("get_time", {}))
        clock = now["time_12h"].replace(" am", " a.m.").replace(" pm", " p.m.")
        return f"It's {now['date']}." if _DAY.search(words) else f"It's {clock}"  # (it ends with a full stop)
    if asked.what == "weather":  # (the internet is there and the brain isn't: its key, its credit, an outage)
        return await _weather(asked.args, box)
    told = await quick.answer(asked, box, words)
    if not told or not told.startswith("Done"):
        if asked.what == "volume" and told:
            return f"The volume is at {_percent(told)} percent." if _percent(told) else None
        return None
    if asked.what == "timer":
        label = f"{asked.args['label']} " if asked.args.get("label") else ""
        return f"Okay, {quick._say_duration(int(asked.args['seconds']))} on the {label}timer."  # noqa: SLF001
    if asked.what == "volume":
        return f"Volume {_percent(told)}." if _percent(told) else "Okay."
    if asked.what == "theme":
        return "Dark mode." if asked.args.get("theme") == "dark" else "Light mode."
    return "Okay."


async def _weather(args: dict[str, Any], box: Any) -> str | None:
    from littlebot.info.weather import WeatherError, get_weather  # noqa: PLC0415

    day = str(args.get("day") or "today").lower()
    try:
        report = await get_weather(box.ctx).report(args.get("place"), days=2 if day in ("today", "tomorrow") else 7)
    except WeatherError:
        return None
    days = [d for d in report.get("forecast") or [] if isinstance(d, dict)]
    now = report.get("now") if isinstance(report.get("now"), dict) else {}
    if day != "today":
        that = days[1] if day == "tomorrow" and len(days) > 1 else next(
            (d for d in days if str(d.get("day", "")).lower().startswith(day)), None)
        if that is None:
            return None
        return (f"{day[:1].upper() + day[1:]}: {str(that.get('conditions', '')).lower()}, between "
                f"{_degrees(that.get('low'))} and {_degrees(that.get('high'))} degrees{_wet(that)}.")
    if not now:
        return None
    high = f" It goes up to {_degrees(days[0].get('high'))} today{_wet(days[0])}." if days else ""
    return f"It's {_degrees(now.get('temperature'))} degrees and {str(now.get('conditions', '')).lower()}.{high}"


def _degrees(v: Any) -> str:
    n = round(float(re.sub(r"[^\d.+-]", "", str(v)) or 0))
    return f"minus {-n}" if n < 0 else str(n)


def _wet(day: dict[str, Any]) -> str:
    chance = round(float(day.get("chance_of_rain_or_snow_percent") or 0))
    a = "an" if chance in (8, 11, 18) or 80 <= chance < 90 else "a"
    return f", with {a} {chance} percent chance of rain or snow" if chance else ""


def _percent(told: str) -> str:
    m = re.search(r"\b(\d{1,3})\b", told)
    return m.group(1) if m else ""


__all__ = ["answer", "sorry"]
