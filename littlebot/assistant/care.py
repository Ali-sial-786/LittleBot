"""The safety and privacy checks the old push-to-talk voice had, for the assistant's brain (``assistant.agent``).

Moved here when the old voice (``brain/conversation.py``) was removed, so the AI voice keeps what was good in it:

* **Worrying words** (``concern``): what was heard is checked with ``safety.content.classify_child_input`` before
  it goes to the model. A worrying category ("my baby swallowed a coin", "help", "there's a fire") alerts the
  parents on the dashboard (``brain.status`` attention, the category only, never the words), and the model is told
  it may be an emergency (``emergency_note``). If the model then fails, the gentle "let's get a grown-up" line is
  said instead of "sorry, try me again".
* **Personal details** (``scrub``): phone numbers, e-mails, addresses, long numbers and the child's nickname (unless
  ``ai.share_child_name``) are taken out before the words go to the cloud. Only the kinds removed are logged.
* **The child's age** (``child_note``, ``age_block``): the system prompt describes the child with their real age
  from the profile and says how to talk to a child; ``ai.min_age_months_for_cloud`` (0 = any age) still stops the
  cloud brain while the child is younger than that.
* **A daily brake** (``DailyCap``): at most ``assistant.max_requests_per_day`` brain requests a day (0 = no cap),
  counted per day in the database (numbers only, no words).
* **"I didn't hear that"** (``DIDNT_HEAR``): the line for a turn that ended with no words (see docs/ASSISTANT.md:
  the voice session decides when to say it).
"""

from __future__ import annotations

import contextlib
import datetime as _dt
import logging
from typing import Any

log = logging.getLogger("littlebot.assistant.care")

SCRUB_MAX_CHARS = 2000  # the assistant's questions can be long (a list, a recipe): only cut past this
DIDNT_HEAR = "Sorry, I didn't catch that. Can you say it again?"
TOO_YOUNG = "My internet brain is switched off for now. A grown-up can change that on the dashboard."
DAILY_CAP = "I've talked a lot today, so my internet brain is resting until tomorrow."
CAP_KEY = "assistant.requests."  # + the day: how many brain requests were made that day
CHILD_TALKS_FROM_MONTHS = 18  # younger than this, the child is described as not talking yet


def concern(ctx: Any, text: str) -> Any:
    """The worrying category of ``text`` (``InputConcern``), or None. A worrying one alerts the parents (the
    dashboard's "Your child may need you", the category only)."""
    try:
        from littlebot.safety.content import classify_child_input  # noqa: PLC0415

        found = classify_child_input(text)
    except Exception:  # noqa: BLE001 - the check failing must not stop the answer
        log.debug("assistant: the concern check failed", exc_info=True)
        return None
    if found is not None:
        log.warning("assistant: worrying words heard (category=%s)", found.category)
        alert(ctx, found.category)
    return found


def worrying(text: str) -> bool:
    """Whether ``text`` has worrying words (no alert: ``concern`` already sent one for this turn)."""
    try:
        from littlebot.safety.content import classify_child_input  # noqa: PLC0415

        return classify_child_input(text) is not None
    except Exception:  # noqa: BLE001
        return False


def alert(ctx: Any, category: str) -> None:
    """Tell the parents' dashboard that someone may need a grown-up (``Topics.BRAIN_STATUS`` attention)."""
    try:
        from littlebot.core.events import Topics  # noqa: PLC0415

        ctx.bus.publish(Topics.BRAIN_STATUS, {"provider": "assistant", "status": "attention", "detail": category},
                        source="assistant")
    except Exception:  # noqa: BLE001
        log.debug("assistant: the parent alert failed", exc_info=True)


def emergency_note(category: str) -> str:
    """The context note for worrying words: what it may be about, and how to answer a child or a grown-up."""
    from littlebot.brain.prompts import EMERGENCY_HINTS  # noqa: PLC0415

    hint = EMERGENCY_HINTS.get(category, "someone may need help")
    return (f"this may be an emergency: LittleBot's safety check thinks {hint}. If a child is talking, calmly and "
            "kindly tell them to get a grown-up right now (no games, jokes or cards). If a grown-up is asking, help "
            "them with clear, practical steps, and say to call emergency services straight away if it could be "
            "serious")


def grown_up_line(found: Any, max_words: int = 30) -> str:
    """The gentle "let's get a grown-up" line for worrying words (when the model can't answer)."""
    try:
        return str(found.reply_for(max_words))
    except Exception:  # noqa: BLE001
        return "Let's find a grown-up right now."


def _nickname(ctx: Any) -> str:
    with contextlib.suppress(Exception):
        return str((ctx.settings.get("profile") or {}).get("nickname") or "").strip()
    return ""


def _share_name(ctx: Any) -> bool:
    try:
        value = ctx.settings.get("ai.share_child_name", ctx.config.ai.share_child_name)
    except Exception:  # noqa: BLE001
        value = getattr(getattr(ctx.config, "ai", None), "share_child_name", True)
    return bool(True if value is None else value)


def scrub(ctx: Any, text: str, *, own_name: bool = False) -> str:
    """``text`` without personal details (``sanitize_user_text_report``) before it goes to the cloud; the child's
    nickname too unless ``ai.share_child_name``. ``own_name``: LittleBot has just asked them for their name, so what they
    call themselves stays. Logs only the kinds removed."""
    try:
        from littlebot.safety.content import sanitize_user_text_report  # noqa: PLC0415

        name = _nickname(ctx)
        out, kinds = sanitize_user_text_report(text, names=[] if _share_name(ctx) or not name else [name],
                                               max_chars=SCRUB_MAX_CHARS, own_name=own_name)
    except Exception:  # noqa: BLE001 - never send the words unchecked: drop them instead
        log.warning("assistant: the privacy scrub failed; the words were not sent", exc_info=True)
        return ""
    if kinds:
        log.info("assistant: removed personal info before thinking: %s", ",".join(kinds))
    return out


def scrub_history(ctx: Any, history: list[dict[str, str]]) -> list[dict[str, str]]:
    """The earlier exchanges with their words (``user``) scrubbed the same way (the session keeps them as heard)."""
    return [{**m, "content": scrub(ctx, m["content"])} if m.get("role") == "user" and m.get("content") else m
            for m in history]


def _policy(ctx: Any) -> Any:
    try:
        return ctx.age_policy()
    except Exception:  # noqa: BLE001
        return None


def age_block(ctx: Any) -> str | None:
    """Why the cloud brain may not answer for this child's age (``ai.min_age_months_for_cloud``), or None."""
    policy = _policy(ctx)
    if policy is None:
        return None
    try:
        if policy.cloud_ai_allowed():
            return None
    except Exception:  # noqa: BLE001
        return None
    return "too_young"


def reply_words(ctx: Any) -> int:
    """How many words an answer to a child may have: the parent's ``ai.max_words`` (the age policy's cap)."""
    try:
        configured = int(ctx.settings.get("ai.max_words", ctx.config.ai.max_words) or ctx.config.ai.max_words)
    except Exception:  # noqa: BLE001
        configured = int(getattr(getattr(ctx.config, "ai", None), "max_words", 60) or 60)
    policy = _policy(ctx)
    try:
        return policy.max_reply_words(configured) if policy is not None else max(3, configured)
    except Exception:  # noqa: BLE001
        return max(3, configured)


def child_name(ctx: Any) -> str | None:
    """The child's nickname for the prompt, only when ``ai.share_child_name`` (cleaned: one plain word)."""
    try:
        from littlebot.brain.prompts import clean_child_name  # noqa: PLC0415

        nick = clean_child_name(_nickname(ctx))
    except Exception:  # noqa: BLE001
        return None
    return nick if nick and _share_name(ctx) else None


def child_note(ctx: Any) -> tuple[str, str]:
    """``(who the child is, how to talk to children)`` for the system prompt, from the profile's real age."""
    from littlebot.brain.prompts import _AGE_GUIDANCE, age_description  # noqa: PLC0415
    from littlebot.safety.policy import age_group_for  # noqa: PLC0415

    policy = _policy(ctx)
    age = getattr(policy, "age_months", None)
    nick = child_name(ctx)
    about = age_description(age)
    young = age is None or age < CHILD_TALKS_FROM_MONTHS
    child = f"{nick}, {about}" if nick else about
    if young:
        child += ", too young to say much yet"
    group = age_group_for(age)
    guidance = _AGE_GUIDANCE.get(group, _AGE_GUIDANCE["preschool"])
    words = reply_words(ctx)
    named = f" (or {nick} by name)" if nick else ""
    how = (f"Children may talk to you too: {'the little one as they grow' if young else nick or 'the child'}"
           f" and children who visit. When the words or voice sound like a child's (simple or baby words, the "
           f"child's name{named}, a who-is-talking note saying a child), answer simply, warmly and briefly for that "
           f"age, in one or two short sentences and never more than {words} words, with concrete words a child "
           f"knows ({guidance.rstrip('.')}). Keep grown-up topics (the news, money, health worries, anything scary) "
           "for the grown-ups. Asking a child about their day, school, friends and what they like is friendly "
           "and fine; never ask one for a full name, an address, a phone number, where their school is or "
           "anything secret. Everyone else is a grown-up: answer them as usual.")
    return child, how


def _day() -> str:
    return (_dt.datetime.now() - _dt.timedelta(hours=4)).strftime("%Y-%m-%d")


class DailyCap:
    """At most ``limit`` brain requests a day (0 = no cap), counted in the database by day (a number only)."""

    def __init__(self, ctx: Any) -> None:
        self.ctx = ctx

    @property
    def limit(self) -> int:
        try:
            return max(0, int(getattr(self.ctx.config.assistant, "max_requests_per_day", 0) or 0))
        except Exception:  # noqa: BLE001
            return 0

    def used(self) -> int:
        try:
            return int(self.ctx.db.kv_get(CAP_KEY + _day(), 0) or 0)
        except Exception:  # noqa: BLE001
            return 0

    def take(self) -> bool:
        """Count one request; False (nothing counted) when today's cap is reached."""
        limit = self.limit
        if limit <= 0:
            return True
        used = self.used()
        if used >= limit:
            if used == limit:  # said once in the log, not for every question
                log.warning("assistant: the brain's daily cap (%d requests) is reached; it rests until tomorrow",
                            limit)
                self._set(used + 1)
            return False
        self._set(used + 1)
        return True

    def _set(self, n: int) -> None:
        with contextlib.suppress(Exception):
            self.ctx.db.kv_set(CAP_KEY + _day(), n)

    def snapshot(self) -> dict[str, int]:
        return {"requests_today": min(self.used(), self.limit) if self.limit else self.used(), "limit": self.limit}


__all__ = ["DAILY_CAP", "DIDNT_HEAR", "TOO_YOUNG", "DailyCap", "age_block", "alert", "child_note", "concern",
           "emergency_note", "grown_up_line", "reply_words", "scrub", "scrub_history"]
