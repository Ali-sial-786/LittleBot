"""What people can ask LittleBot: ideas for "what can you do?", only with what is set up on this robot.

Asked that, it described its faces and its dashboard, and left out what a family uses every day: timers, reminders,
lists, messages, music, the baby log. Every idea here belongs to a part of LittleBot and is offered only while that part
works, so it never proposes what isn't there. The card (littlebot/screens/cards/ideas.py) shows a few at a time, others
the next time; a tap on one asks it.
"""

from __future__ import annotations

import logging
import random
from collections import deque
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

log = logging.getLogger("littlebot.assistant")

ON_THE_CARD = 6  # ideas at a time


@dataclass(frozen=True)
class Idea:
    label: str  # the kind of thing, in a word or two ("Timers")
    say: str  # what to say, word for word
    needs: str = ""  # the skill it takes (SkillHub), or "games" / "media" / "activities" / "cloud"; "" = always there
    does: str = ""  # for the spoken summary ("set timers"); only the first idea of a part has one
    # False: it would leave something behind (a reminder, a message to Dad, a wrong birthday), so a tap only says how
    try_it: bool = True

    @property
    def spec(self) -> dict[str, Any]:
        """As the card takes it."""
        return {"label": self.label, "say": self.say, **({} if self.try_it else {"try_it": False})}


IDEAS: tuple[Idea, ...] = (
    Idea("Timers", "Set a pasta timer for 8 minutes", does="set timers"),
    Idea("Reminders", "Remind me at 5 to call Grandma", "reminders", "remind you of things", try_it=False),
    Idea("Alarms", "Wake me up at 7 every weekday", "reminders", try_it=False),
    Idea("Lists", "Add milk to the shopping list", "lists", "keep your lists", try_it=False),
    Idea("Calendar", "What's on my calendar tomorrow?", "calendar", "read your calendar"),
    Idea("Music", "Play some jazz", "music", "play music"),
    Idea("Weather", "Do I need an umbrella today?", "cloud", "tell the weather"),
    Idea("Videos", "Play Baby Shark", "media", "play videos"),
    Idea("Quiz", "Let's play trivia", "voice_games", "play games"),
    Idea("Riddles", "Tell me a riddle", "voice_games"),
    Idea("Hangman", "Let's play hangman", "voice_games"),
    Idea("Games", "Let's play bubbles", "games", "play games"),
    Idea("Stories", "Tell me a story about a brave dragon", "cloud", "tell stories"),
    Idea("Songs", "Sing Twinkle Twinkle Little Star", "cloud"),
    Idea("Questions", "How far away is the moon?", "cloud", "answer almost any question"),
    Idea("Homework", "What is 12 times 14?", does="do sums"),
    Idea("Recipes", "How do I make pancakes?", "cloud"),
    Idea("Messages", "Tell Dad lunch is in the fridge", "messages", "pass on messages", try_it=False),
    Idea("Memory", "Remember that Grandma's birthday is May 3rd", "memory", "remember things for you", try_it=False),
    Idea("Baby log", "When did the baby last eat?", "baby_log", "keep the baby's log"),
    Idea("Baby camera", "Show me the baby camera", "nanit", "show the baby camera"),
    Idea("Front door", "Show me the front door", "doorcam", "show who is at the door"),
    Idea("Smart home", "Turn off the kitchen lights", "home", "control the lights", try_it=False),
    Idea("Photos", "Take a picture of us", "camera", "take pictures"),
    Idea("Interpreter", "Be my interpreter for Spanish", "translator", "translate"),
    Idea("News", "What's in the news today?", "briefing", "tell you the news"),
    Idea("Traffic", "What's the traffic like to work?", "traffic", "check the traffic"),
    Idea("Lost phone", "Where is my phone?", "find_phone", "find your phone", try_it=False),
    Idea("Dancing", "Do a little dance", "moves", "dance"),
    Idea("Routines", "When I say good night, turn off the lights", "routines", try_it=False),
    Idea("Me", "Be a bit funnier", "persona", try_it=False),
    Idea("Dark mode", "Switch to dark mode"),
)


def _has(ctx: Any, needs: str) -> bool:
    if not needs:
        return True
    try:
        if needs == "cloud":
            return not ctx.config.is_offline and bool(ctx.privacy.cloud_enabled)
        if needs == "games":
            return getattr(ctx, "games", None) is not None
        if needs == "media":
            media = getattr(ctx, "media", None)
            return media is not None and (bool(media.search_allowed()) or bool(media.list_items()))
        hub = getattr(ctx, "skills", None)
        skill = hub.get(needs) if hub is not None and hasattr(hub, "get") else None
        return skill is not None and bool(skill.available())
    except Exception:  # noqa: BLE001 - an idea is a nicety: what can't say whether it works isn't offered
        return False


def available(ctx: Any) -> list[Idea]:
    """The ideas for what works on this robot, in the order above."""
    has: dict[str, bool] = {}
    return [i for i in IDEAS if has.setdefault(i.needs, _has(ctx, i.needs))]


def pick(ideas: Sequence[Idea], shown: deque[str], n: int = ON_THE_CARD, rng: random.Random | None = None) -> list[Idea]:
    """``n`` of them for a card: not those shown lately (``shown``, which it keeps up to date), of ``n`` different kinds,
    the everyday ones (first in the list) the first time."""
    new = [i for i in ideas if i.say not in shown]
    if len(new) < n:  # they have seen them all: from the start again
        shown.clear()
        new = list(ideas)
    if shown:
        (rng or random).shuffle(new)
    out: list[Idea] = []
    for i in new:
        if len(out) < n and not (i.needs and i.needs != "cloud" and any(i.needs == o.needs for o in out)):
            out.append(i)
    shown.extend(i.say for i in out)
    return out


def spoken(ideas: Sequence[Idea], *, card: bool = True) -> str:
    """ "I can set timers, keep your lists, play music and games, and answer almost any question. Tap one to try it ..." """
    does = list(dict.fromkeys(i.does for i in ideas if i.does))
    most = [d for d in ("set timers", "remind you of things", "keep your lists", "play music", "play games",
                        "tell stories", "answer almost any question") if d in does]
    does = most if len(most) >= 3 else does[:5]
    if "play music" in does and "play games" in does:
        does[does.index("play music")] = "play music and games"
        does.remove("play games")
    said = ", ".join(does[:-1]) + ", and " + does[-1] if len(does) > 2 else " and ".join(does)
    return f"I can {said}. " + ("Tap one of these to try it, or just ask me." if card else "Just ask me.")


def summary(ctx: Any) -> str:
    """For the brain's ``describe_yourself``: everything that works here, with an example of each."""
    return "Things people can ask me here (all of these work): " + "; ".join(
        f"{i.label}: \"{i.say}\"" for i in available(ctx)) + "."


SHOWN: deque[str] = deque(maxlen=len(IDEAS))  # what the card showed lately


async def answer(ctx: Any, *, shown: deque[str] | None = None) -> str:
    """ "What can you do?": the card with a few ideas, and the words that go with it."""
    ideas = available(ctx)
    some = pick(ideas, SHOWN if shown is None else shown)
    screens = getattr(ctx, "screens", None)
    up = False
    if screens is not None and some:
        try:
            shown_now = await screens.show({"card": "ideas", "ideas": [i.spec for i in some]}, source="assistant")
            up = bool(shown_now.get("ok"))
        except Exception:  # noqa: BLE001
            log.warning("assistant: the ideas card failed", exc_info=True)
    return spoken(ideas, card=up)


__all__ = ["IDEAS", "Idea", "answer", "available", "pick", "spoken", "summary"]
