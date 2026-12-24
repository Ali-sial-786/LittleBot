"""Meeting somebody new.

Somebody LittleBot has never heard before talks with it. They get their answer first, like anyone; then LittleBot asks for
their name, and says why: to remember their voice. When they tell it, they are put on Who's who (the dashboard's Profile
page) together with their voiceprint, and the next time LittleBot knows who is talking. If they'd rather not, nothing is
kept, and it doesn't ask again.

It asks (:meth:`Meeting.question`) only

* while the parent's switch "Recognise family voices" is on (and ``assistant.ask_names``);
* when it is quite sure it is nobody it knows (:data:`littlebot.voices.likeness.NEW`), from at least :data:`ENOUGH_S` of
  their voice: until then it just goes on talking with them, and may ask after a later answer;
* once in a conversation, and never while a game, a video or an alarm is on its mind, or it has just asked something else.

What they answer is mostly a name and nothing else, which :meth:`Meeting.name_in` understands by itself ("I'm Sam", "my
name is Sam", "call me Sam"). Everything else ("Sam, and that's my brother over there", "guess!", "why do you ask?") goes
to the brain, which knows that LittleBot has asked (:meth:`Meeting.note`) and has a tool for the name
(``remember_person``). Names are said by people and written down by speech-to-text, so the first thing LittleBot does with
one is to say it: whoever hears it wrong corrects it, and the new name takes the old one's place.

Who said "no thanks" is remembered in memory only, by their voiceprint, until LittleBot is restarted; whoever didn't
answer is asked again another time (:class:`Strangers`).
"""

from __future__ import annotations

import logging
import re
import time
from collections.abc import Callable, Sequence
from typing import Any

import numpy as np

from littlebot.voices.likeness import NEW, Saved, Sketch

log = logging.getLogger("littlebot.assistant")

ENOUGH_S = 1.5  # of their voice, before it says it is new
SAME = 1.0  # odds (littlebot/voices/likeness.py): it is a stranger who has been asked before
NOT_SOON_S = 3600.0  # ... and didn't answer: not again for so long
MOST_STRANGERS = 20
# Said right after the answer. Each says openly what the name is for, and ends in the question: then they answer it.
QUESTIONS = (
    "By the way, I don't think we've met, and I'd like to remember your voice for next time. What's your name?",
    "Your voice is new to me, and I'd like to know it next time. What's your name?",
    "I don't know your voice yet, and I'd love to remember it. What's your name?",
)
AGAIN = "Sorry, I didn't catch the name. What should I call you?"
NICE = ("Nice to meet you, {name}! I'll know your voice next time.",
        "Hi {name}, lovely to meet you! I'll remember your voice.")
KNOWN = "Hi {name}! Now I know your voice too."
RENAMED = "Oh, {name}! Sorry. I'll remember it."
TAKEN = "I already know another {name}, with a different voice. What else can I call you?"
JUST_NICE = "Nice to meet you, {name}!"
FULL = ("Nice to meet you, {name}! My list of people is full, though, so I can't remember your voice until a grown-up "
        "makes room on my dashboard.")
FINE = "That's fine, no problem."
_LEAD = re.compile(r"(?:(?:hi|hello|hey|oh|okay|ok|yes|yeah|sure|well|so|um+|uh+|er+|no|sorry)[ ,.!]+)*", re.IGNORECASE)
_CALLED = re.compile(r"(?:you can |please |just )*(?:call me|(?:my|the) name(?:'s| is)|(?:i'm|i am) called|"
                     r"(?:they|people|everyone) calls? me|i go by|name's) (?P<name>.+)", re.IGNORECASE)
_IS = re.compile(r"(?:it's|it is|i'm|i am|this is|that's|i said) (?P<name>.+)", re.IGNORECASE)
_AFTER = re.compile(r"(?:,? (?:please|here|by the way|not \S+|what's yours|and you|nice to meet you(?: too)?))+$",
                    re.IGNORECASE)
_WORD = re.compile(r"[^\W\d_][\w'’-]{1,19}")
NO = re.compile(r"(?:(?:no|nope|nah|sorry|um+|uh+|oh|well)[ ,.!]*)*(?:no|nope|nah|no,? thank(?:s| you)|never ?mind|not now|"
                r"not today|maybe later|i(?:'d| would) rather not(?: say)?|i don't want to(?: say| tell you)?|"
                r"(?:it's|that's) (?:private|none of your business)|don't(?: remember (?:me|it|my voice|that))?|"
                r"please don't)(?: (?:thanks|thank you))?[ .!]*", re.IGNORECASE)


class Strangers:
    """The voices that were asked for a name and didn't give one. In memory only."""

    def __init__(self, now: Callable[[], float] = time.monotonic) -> None:
        self._now = now
        self._asked: list[tuple[float, np.ndarray, float]] = []  # (not again before, voiceprint, seconds behind it)

    def add(self, voice: Sketch, for_s: float = NOT_SOON_S) -> None:
        if voice.voiceprint is not None:
            self._asked = [*self._asked, (self._now() + for_s, voice.voiceprint, voice.seconds)][-MOST_STRANGERS:]

    def asked(self, voice: Sketch) -> bool:
        """This voice was asked not long ago, or said no."""
        now, mine = self._now(), voice.voiceprint
        self._asked = [a for a in self._asked if now < a[0]]
        return mine is not None and any(x >= SAME for x in Saved(self._asked, mine.size).odds(mine, voice.seconds))


class Meeting:
    """One conversation's (session.py). ``people()``: who is on Who's who; ``strangers``: shared by all of them."""

    def __init__(self, strangers: Strangers, *, people: Callable[[], Sequence[dict[str, Any]]],
                 robot_name: str = "LittleBot") -> None:
        self.strangers = strangers
        self._people = people
        self._robot = robot_name
        self.begin()

    def begin(self) -> None:
        """The conversation begins, or somebody else has it now."""
        self.asked = False  # they were asked in this conversation
        self.waiting = False  # ... and what they say next is the answer
        self.told = ""  # they have said a name LittleBot doesn't know, unasked ("Hi, I'm Tom")
        self.person: dict[str, Any] | None = None  # who was met in this conversation (a Who's who row)
        self._again = 0

    # ------------------------------------------------------------ asking
    def is_new(self, heard: Any, voice: Sketch) -> bool:
        """It is quite sure that nobody LittleBot knows is talking. ``heard``: whose voice it is, as far as it can tell
        (``voices.service.Heard``); ``voice``: all it has heard of it."""
        if self.person is not None or heard is None or heard.match is not None or voice.seconds < ENOUGH_S:
            return False
        return (heard.new if heard.new is not None else float(heard.reason == "nobody")) >= NEW

    def question(self, heard: Any, voice: Sketch, turn: int = 0) -> str:
        """What to ask after the answer, or ""."""
        if self.asked or not self.is_new(heard, voice) or self.strangers.asked(voice):
            return ""
        return QUESTIONS[turn % len(QUESTIONS)]

    def was_asked(self, voice: Sketch) -> None:
        """They have heard the question."""
        self.asked = self.waiting = True
        self.strangers.add(voice)

    def said_no(self, voice: Sketch) -> str:
        """They'd rather not: what LittleBot says to that."""
        self.asked, self.waiting = True, False
        self.strangers.add(voice, float("inf"))
        return FINE

    # ------------------------------------------------------------ their answer
    def name_in(self, text: str) -> str:
        """The name in a turn that says a name and nothing else ("I'm Sam", "it's Sam Miller", after the question "Sam" is
        left to the brain: "Nothing" and "Why" look just like it), or ""."""
        t = " ".join(str(text or "").replace("’", "'").split()).strip(" .!?,")
        t = t[_LEAD.match(t).end():]  # type: ignore[union-attr] - it matches nothing at least
        m = _CALLED.fullmatch(t) or _IS.fullmatch(t)
        return self._name(_AFTER.sub("", m.group("name"))) if m is not None else ""

    def _name(self, words: str) -> str:
        """``words`` if they are a name: one to three, capitalised, not "tired" or "Monday"."""
        from littlebot.voices.naming import NOT_NAMES  # noqa: PLC0415

        parts = words.strip(" .!?,").split()
        if not 1 <= len(parts) <= 3 or any(not _WORD.fullmatch(p) or not p[0].isupper() for p in parts):
            return ""
        if any(p.lower() in NOT_NAMES or p.lower().endswith("'s") for p in parts) or \
                parts[0].lower() == self._robot.lower():
            return ""
        return " ".join(parts)

    def declines(self, text: str) -> bool:
        """The whole turn says that they'd rather not."""
        return NO.fullmatch(" ".join(str(text or "").replace("’", "'").split())) is not None

    def note(self) -> str:
        """For the brain, when what they say next answers the question; "" otherwise."""
        if self.waiting:
            return ("you have just asked the person talking for their name, because you don't know their voice and would "
                    "like to remember it. If they tell you their name (a bare name is one), call remember_person with it "
                    "and greet them by it in one short sentence. If they'd rather not say, call it with declined true "
                    "and tell them that's fine. If they talk about something else, answer that. Don't ask for the name "
                    "again")
        if self.person is not None:
            return (f"you have only just met {self.person['name']}: if they correct the name (misheard, or another "
                    "spelling), call remember_person with the right one")
        return ""

    # ------------------------------------------------------------ and what comes of it
    def meet(self, voices: Any, voice: Sketch, name: str, *, role: str = "", child: bool = False, turn: int = 0) -> str:
        """The person talking is called ``name``: they go on Who's who, and their ``voice`` with it (``voices``: the voice
        recognition, None while it is off); or the name they gave a moment ago is put right. -> what to say."""
        before = self.person
        if before is not None:
            try:
                self.person = voices.store.people.update_person(int(before["id"]), name=name)
            except (AttributeError, KeyError, ValueError):
                return AGAIN
            return RENAMED.format(name=self.person["name"])
        if voices is None or voice.voiceprint is None:
            self.waiting = False
            return JUST_NICE.format(name=name)
        result = voices.meet(name, voice.voiceprint, voice.seconds, role=role, child=child)
        if not result.get("ok"):
            log.info("they told their name; not remembered (%s)", result.get("reason"))
        return self.met(name, result, turn)

    def met(self, name: str, result: dict[str, Any], turn: int = 0) -> str:
        """What to say about the name they gave: ``result`` as from ``voices.service.meet``."""
        reason, person = str(result.get("reason") or ""), result.get("person")
        self.waiting = False
        if result.get("ok"):
            self.person = person
            return (NICE[turn % len(NICE)] if result.get("new") else KNOWN).format(name=person["name"])
        if reason in ("same_name", "name") and self._again < 1:
            self._again, self.waiting = self._again + 1, True
            return TAKEN.format(name=name) if reason == "same_name" else AGAIN
        return (FULL if reason == "full" else JUST_NICE).format(name=name)


TOOL = {
    "name": "remember_person",
    "description": "Remember the person who is talking to you now: their name goes on LittleBot's list of people together "
                   "with their voice, so you know them next time. Call it when they tell you their own name and your "
                   "notes don't say already that you know who is talking (your notes say when you have asked them), or "
                   "when somebody you have only just met corrects the name. Never for somebody they only talk about, and "
                   "never with a guess. Then greet them by the name in one short sentence.",
    "parameters": {"type": "object", "additionalProperties": False, "required": ["name"], "properties": {
        "name": {"type": "string", "description": "the name as they want to be called; empty with declined"},
        "role": {"type": "string", "description": "who they are to the family, only if they said so (\"Ali's friend\", "
                                                  "\"the neighbour\")"},
        "child": {"type": "boolean", "description": "true only if what they said shows that they are a child"},
        "declined": {"type": "boolean", "description": "true: they were asked and would rather not say"}}}}


__all__ = ["AGAIN", "ENOUGH_S", "FINE", "FULL", "JUST_NICE", "KNOWN", "NICE", "QUESTIONS", "RENAMED", "TAKEN", "TOOL",
           "Meeting", "Strangers"]
