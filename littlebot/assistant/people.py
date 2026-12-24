"""The people LittleBot knows, one by one: what it remembers about each, and new memories after every chat.

Everyone on Who's who (the dashboard's Profile page; ``vision.faces.PeopleStore``) is someone LittleBot knows: the
family, and visitors such as a nephew who comes over often. When it knows who is talking (voice or face
recognition, "I'm Sam", or the brain's ``talking_with`` tool), the brain is told, for that turn:

* **who they are** and, for someone ticked "a child who talks to LittleBot", to talk to them as to a child and keep
  them company: ask about their day, school or daycare, and follow up (``talking_notes``);
* **what it remembers about them**, each with when it was said ("3 days ago"), so it can ask how the football
  game went (``Memory.about``);
* **when they last talked** (the first turns of a chat only), so a visit after a week starts with "how have you
  been?" and not mid-way.

**New memories** (``assistant.people_memories``, on by default): the session keeps who said what (:class:`Diary`, in
RAM, for that session only). After a chat in which it recognised someone, one small model request reads it and
picks out what is worth remembering about the people it knows (``keep``): lasting facts (age, school, friends,
favourite things) and what is going on in their life. Each becomes a memory about that person in the Memory skill
(littlebot/skills/memory.py: on the robot, listed on the dashboard's Assistant page, each with a Forget button).
Nothing is kept from a chat in which nobody was recognised. The request goes through the same brakes as an answer
(the privacy scrub, offline mode, the cloud switch, the minimum age, the daily cap).
"""

from __future__ import annotations

import asyncio
import contextlib
import dataclasses
import inspect
import logging
import re
import time
from typing import Any, Callable

log = logging.getLogger("littlebot.assistant.people")

TALKED_KEY = "assistant.people.talked."  # + the person's id: when (time.time) a chat with them last ended
NOTE_FACTS = 12  # a person's memories told to the brain while they talk (the most recently said)
KNOWN_FACTS = 20  # ... and to the request that picks new ones out (so it doesn't repeat them)
DIARY_TURNS = 60  # a session's turns kept for the memories (the last ones)
DIARY_CHARS = 600  # of each side of a turn
MAX_NEW = 6  # new memories from one chat, at most
MIN_WORDS = 4  # a recognised person said fewer words than this in the whole chat: nothing to keep
AWAY_S = 4 * 3600.0  # last talked longer ago than this: "you last talked ... ago" is told
SOMEONE = "Someone"

CHILD = ("{name} is a child: talk to them as to a child (simple, warm, short). When they are just talking to you, "
         "keep them company like a friend: after your answer ask one easy question about their day, school or "
         "daycare, their friends or what they have been playing, or about something you remember of them, and go "
         "on from what they tell you, a turn at a time")
KEPT = ("what {name} tells you about their life is kept for you after the chat: no remember tool for it unless they "
        "ask you to remember something")
AWAY = ("you last talked with {name} {ago}: it is your first chat since, so ask how they have been or how "
        "something they told you about went (once, when it fits)")
CHILD_VOICE = "the voice talking sounds like a child's"
WHICH_CHILD = ("the children you know are {names}: if they are chatting with you and it isn't clear which one it "
               "is, ask their name in a friendly way (once), and call talking_with when they say it")

DIARY_SYSTEM = """You keep a small home robot's memories of the people it talks with. Below is one chat it just \
had: each line starts with who spoke, as far as the robot could tell ("Someone": it didn't know; a name with a \
question mark: it wasn't sure). Pick out what is worth remembering about the people on its list for the next \
time they talk:
- lasting facts about them: their age, school or daycare, class or teacher, friends, pets, family, favourite \
things, hobbies, what they are proud of or don't like;
- what is going on in their life that the robot could ask about next time: a trip, a game on Saturday, a loose \
tooth, a test, a new job. Say the day it is for when they said one ("on Saturday, December 5").
Only what they said themselves, or what someone clearly said about them. Nothing from the robot's own words, no \
guesses, nothing about people who aren't on the list, nothing from a line whose speaker is unsure unless the \
words themselves make clear who it is about. No passing chit-chat, moods of the moment, questions or commands to \
the robot. Never addresses, phone numbers, passwords, health or money worries, or anything said in confidence.
Each memory is one short sentence in the third person that names the person and stands alone ("Sam's best \
friend at school is Leo"). Leave out what is already remembered, unless it changed: then write the new fact.
Answer with one line per memory, as: Name | memory. At most {n} lines. Nothing worth keeping: answer with just: none."""


def enabled(ctx: Any) -> bool:
    """``assistant.people_memories``: new memories are kept after a chat with someone it recognised."""
    return bool(getattr(ctx.config.assistant, "people_memories", True))


def _store(ctx: Any) -> Any:
    from littlebot.vision.faces import PeopleStore  # noqa: PLC0415

    return PeopleStore(ctx.db)


def rows(ctx: Any) -> list[dict[str, Any]]:
    """Everyone on Who's who who talks: ``{id, name, role, child, ...}``, without the little one of the profile
    (too young to talk; ``who.child_test``). [] when there is no list (no database, a test)."""
    try:
        from littlebot.assistant.who import child_test  # noqa: PLC0415

        little = child_test(ctx)
        return [p for p in _store(ctx).people() if not little(str(p["name"]), str(p.get("role") or ""))]
    except Exception:  # noqa: BLE001 - knowing people is a bonus
        log.debug("people: no list", exc_info=True)
        return []


def person(ctx: Any, person_id: int) -> dict[str, Any] | None:
    return next((p for p in rows(ctx) if int(p["id"]) == int(person_id)), None)


def by_name(ctx: Any, name: Any) -> dict[str, Any] | None:
    """The one person called ``name`` (a first name, or "Dad", is enough: ``voices.naming.called``), or None (nobody, or two
    of them)."""
    from littlebot.voices.naming import called  # noqa: PLC0415

    same = called(str(name or ""), rows(ctx))
    return same[0] if len(same) == 1 else None


def label(p: dict[str, Any]) -> str:
    """ "Sam (Ali's nephew, a child)"."""
    bits = [b for b in (str(p.get("role") or ""), "a child" if p.get("child") else "") if b]
    return f"{p['name']} ({', '.join(bits)})" if bits else str(p["name"])


def roster_note(ctx: Any) -> str:
    """For the brain: the people it knows by name ("the people you know: Ali (dad), Sam (Ali's nephew, a
    child)"), or ""."""
    people = rows(ctx)
    return "the people you know: " + ", ".join(label(p) for p in people) if people else ""


def ago(seconds: float) -> str:
    """How long ago, in words a note can use: "earlier today", "yesterday", "3 days ago", "2 weeks ago"."""
    days = int(max(0.0, seconds) // 86400)
    if days < 1:
        return "earlier today"
    if days == 1:
        return "yesterday"
    if days < 14:
        return f"{days} days ago"
    if days < 60:
        return f"{days // 7} weeks ago"
    if days < 365:
        return f"about {days // 30} months ago"
    return "over a year ago"


def _when(seconds: float) -> str:
    return "today" if seconds < 86400 else ago(seconds)


def _memory(ctx: Any) -> Any:
    hub = getattr(ctx, "skills", None)
    mem = hub.get("memory") if hub is not None and hasattr(hub, "get") else None
    try:
        return mem if mem is not None and mem.available() else None
    except Exception:  # noqa: BLE001
        return None


def remembered(ctx: Any, name: str, limit: int = NOTE_FACTS, *, now: Callable[[], float] = time.time) -> list[str]:
    """What is remembered about ``name``, most recently said first, each with when ("... (3 days ago)")."""
    mem = _memory(ctx)
    if mem is None:
        return []
    try:
        facts = mem.about(name, limit)
    except Exception:  # noqa: BLE001
        log.debug("people: no memories", exc_info=True)
        return []
    t = now()
    return [f"{fact.replace(';', ',').replace('|', ',')} ({_when(t - at)})" for fact, at in facts]


def last_talked(ctx: Any, person_id: int) -> float | None:
    try:
        at = ctx.db.kv_get(TALKED_KEY + str(int(person_id)))
        return float(at) if at else None
    except Exception:  # noqa: BLE001
        return None


def mark_talked(ctx: Any, person_id: int, at: float | None = None) -> None:
    with contextlib.suppress(Exception):
        ctx.db.kv_set(TALKED_KEY + str(int(person_id)), float(time.time() if at is None else at))


def _memories_of(ctx: Any, name: str) -> Any:
    """The Memory skill (also while it is switched off), for what it holds about somebody who isn't on Who's who as ``name``
    any more; None: there is none, or somebody else on the list has that name (then whose they are can't be told)."""
    hub = getattr(ctx, "skills", None)
    mem = hub.get("memory") if hub is not None and hasattr(hub, "get") else None
    return None if any(str(p["name"]).lower() == name.lower() for p in _store(ctx).people()) else mem


def renamed(ctx: Any, before: str, after: str) -> int:
    """Somebody on Who's who is called ``after`` now, not ``before``: what is remembered about them goes with them. How many
    memories."""
    try:
        mem = _memories_of(ctx, before)
        return int(mem.renamed(before, after)) if mem is not None else 0
    except Exception:  # noqa: BLE001
        log.warning("people: the memories about somebody who was renamed couldn't be changed", exc_info=True)
        return 0


def forget(ctx: Any, person: dict[str, Any]) -> int:
    """``person`` (a Who's who row) was taken off the list: what is remembered about them goes, too, and when they last
    talked. How many memories."""
    with contextlib.suppress(Exception):
        ctx.db.kv_delete(TALKED_KEY + str(int(person["id"])))
    try:
        mem = _memories_of(ctx, str(person["name"]))
        return int(mem.forget_about(str(person["name"]))) if mem is not None else 0
    except Exception:  # noqa: BLE001 - the person is gone anyway
        log.warning("people: the memories about somebody who was deleted couldn't be removed", exc_info=True)
        return 0


def may_ask_name(ctx: Any) -> bool:
    """LittleBot may ask whoever is talking for their name: somebody new (meeting.py), or which of the children it knows this
    is (``WHICH_CHILD``)."""
    cfg = ctx.config.assistant
    if getattr(cfg, "ask_names", False) and getattr(cfg, "listen_to", "") == "starter" and \
            getattr(ctx.privacy, "voice_recognition_enabled", False):
        return True
    return any(p.get("child") for p in rows(ctx))


def talks_as_a_child(ctx: Any, who: Any, child_voice: bool) -> bool:
    """The person talking (``assistant.who.Who``, sure) is a child: a grown-up has said so on Who's who. Whoever LittleBot has
    put there itself is judged by their voice (``child_voice``: it sounds like a child's) until a grown-up has looked."""
    row = person(ctx, int(who.person_id)) or {}
    return bool(row.get("child") or row.get("met") and child_voice)


def talking_notes(ctx: Any, who: Any, *, fresh: bool = False, child_voice: bool = False,
                  now: Callable[[], float] = time.time) -> list[str]:
    """For the brain, about the person talking (``assistant.who.Who``, sure): a child's way of talking (``child_voice``: their
    voice sounds like a child's), what it remembers about them and, in a chat's first turns (``fresh``), when they last
    talked."""
    if who is None or not getattr(who, "sure", False):
        return []
    name = str(who.name)
    row = person(ctx, int(who.person_id)) or {}
    notes: list[str] = []
    if row.get("child"):
        notes.append(CHILD.format(name=name))
    elif talks_as_a_child(ctx, who, child_voice):
        notes.append(CHILD_VOICE)
    facts = remembered(ctx, name, now=now)
    if facts:
        notes.append(f"what you remember about {name}, to use naturally (never recite it): " + " | ".join(facts))
    if fresh:
        at = last_talked(ctx, int(who.person_id))
        if at is not None and now() - at >= AWAY_S:
            notes.append(AWAY.format(name=name, ago=ago(now() - at)))
    if enabled(ctx) and _memory(ctx) is not None:
        notes.append(KEPT.format(name=name))
    return notes


def child_voice_notes(ctx: Any) -> list[str]:
    """For the brain, when a child's voice it couldn't put a name to is talking."""
    kids = [str(p["name"]) for p in rows(ctx) if p.get("child")]
    if not kids:
        return [CHILD_VOICE]
    from littlebot.vision.faces import join_names  # noqa: PLC0415

    return [CHILD_VOICE, WHICH_CHILD.format(names=join_names(kids))]


# ------------------------------------------------------------------ new memories after a chat
@dataclasses.dataclass
class Diary:
    """Who said what in one voice session (RAM only, dropped with the session): what ``keep`` reads."""

    turns: list[tuple[str, str, str]] = dataclasses.field(default_factory=list)  # (who, their words, LittleBot's)
    sure: dict[int, str] = dataclasses.field(default_factory=dict)  # person id -> name: recognised for sure
    words: int = 0  # said by people recognised for sure

    def add(self, who: Any, user: str, robot: str) -> None:
        """One turn: ``who`` (``assistant.who.Who`` or None) said ``user``, LittleBot answered ``robot``."""
        user, robot = " ".join(str(user or "").split()), " ".join(str(robot or "").split())
        if not user:
            return
        name = SOMEONE
        if who is not None and getattr(who, "name", ""):
            name = str(who.name) if who.sure else f"{who.name}?"
            if who.sure:
                self.sure[int(who.person_id)] = str(who.name)
                self.words += len(user.split())
        self.turns.append((name, user[:DIARY_CHARS], robot[:DIARY_CHARS]))
        del self.turns[:-DIARY_TURNS]

    def put_right(self, before: dict[str, Any], person: dict[str, Any] | None) -> None:
        """What was written down as said by ``before`` (a Who's who row) was said by ``person``, or by nobody it knows: a
        name was misheard."""
        old, new = str(before["name"]), str(person["name"]) if person is not None else SOMEONE
        if self.sure.pop(int(before["id"]), None) is None:
            return
        if person is not None:
            self.sure[int(person["id"])] = new
        self.turns = [(new if who == old else who, user, robot) for who, user, robot in self.turns]

    def worth_reading(self) -> bool:
        return bool(self.sure) and self.words >= MIN_WORDS


def parse(text: str, names: dict[str, str], limit: int = MAX_NEW) -> list[tuple[str, str]]:
    """``(name, memory)`` from the model's lines ("Sam | Sam's best friend is Leo"); only the people in
    ``names`` (lower case -> as kept), at most ``limit``."""
    out: list[tuple[str, str]] = []
    for line in str(text or "").splitlines():
        line = line.strip().lstrip("-*• ").strip()
        if "|" not in line:
            continue
        who, _, fact = line.partition("|")
        name = names.get(" ".join(who.split()).strip(" :.").lower())
        fact = " ".join(fact.split()).strip(" \"'")
        if name is None or len(fact.split()) < 3 or len(fact) > 300:
            continue
        if not re.search(rf"\b{re.escape(name.split()[0])}\b", fact, re.I):
            fact = f"{name}: {fact}"  # (told to name them: a memory must stand alone)
        out.append((name, fact))
        if len(out) >= limit:
            break
    return out


def _today(ctx: Any) -> str:
    try:
        from littlebot.info.clock import now_info  # noqa: PLC0415

        tz = getattr(ctx.config.info, "timezone", "") or None
        try:
            return str(now_info(tz)["date"])
        except ValueError:
            return str(now_info(None)["date"])
    except Exception:  # noqa: BLE001
        return time.strftime("%A, %B %d, %Y")


async def keep(svc: Any, diary: Diary, *, now: Callable[[], float] = time.time) -> int:
    """After a session: remember when its people last talked, and keep what the chat brought up about the people
    LittleBot knows (one small model request). How many memories were kept or refreshed. Never raises (except
    cancellation)."""
    ctx = svc.ctx
    for pid in diary.sure:
        mark_talked(ctx, pid, now())
    mem = _memory(ctx)
    if not enabled(ctx) or mem is None or not diary.worth_reading():
        return 0
    from littlebot.assistant import care  # noqa: PLC0415

    brain = svc.brain
    cap = getattr(brain, "_cap", None)
    if care.age_block(ctx) or (cap is not None and not cap.take()):  # a cloud request too: the same brakes
        return 0
    people = rows(ctx)
    names = {str(p["name"]).lower(): str(p["name"]) for p in people}
    if not names:
        return 0
    lines = []
    for who, user, robot in diary.turns:
        said = care.scrub(ctx, user)
        if said:
            lines.append(f"{who}: {said}")
            if robot:
                lines.append(f"Robot: {robot}")
    known = [f"- {fact}" for name in diary.sure.values() for fact in remembered(ctx, name, KNOWN_FACTS, now=now)]
    content = (f"Today is {_today(ctx)}.\nThe people on its list: {', '.join(label(p) for p in people)}.\n"
               + ("Already remembered:\n" + "\n".join(dict.fromkeys(known)) + "\n" if known else "")
               + "The chat:\n" + "\n".join(lines))
    kwargs: dict[str, Any] = {"effort": "minimal"}
    try:
        provider = brain.provider()
        params = inspect.signature(provider.reply).parameters
        kwargs = {k: v for k, v in kwargs.items() if k in params}
    except (TypeError, ValueError):
        pass
    except Exception:  # noqa: BLE001 - no model to ask
        log.debug("people: no model for the memories", exc_info=True)
        return 0
    try:
        reply = await provider.reply([{"role": "user", "content": content}],
                                     system=DIARY_SYSTEM.format(n=MAX_NEW), max_tokens=500,
                                     timeout=ctx.config.assistant.reply_timeout_seconds, **kwargs)
    except asyncio.CancelledError:
        raise
    except Exception as e:  # noqa: BLE001 - no new memories this time
        log.info("people: the memories of this chat were not kept (%s)", getattr(e, "kind", "") or type(e).__name__)
        return 0
    kept = 0
    for name, fact in parse(str(getattr(reply, "text", "") or ""), names):
        try:
            out = str(mem.keep_about(name, fact))
        except Exception:  # noqa: BLE001
            log.debug("people: a memory wasn't kept", exc_info=True)
            continue
        if out.startswith("ok") and "already knew" not in out:
            kept += 1
    # (how many only: the memories themselves are on the dashboard's Assistant page)
    log.info("people: %d new memories kept after a chat with %d person(s) on Who's who", kept, len(diary.sure))
    return kept


__all__ = ["Diary", "ago", "by_name", "child_voice_notes", "enabled", "forget", "keep", "label", "last_talked",
           "mark_talked", "may_ask_name", "parse", "person", "remembered", "renamed", "roster_note", "rows",
           "talking_notes", "talks_as_a_child"]
