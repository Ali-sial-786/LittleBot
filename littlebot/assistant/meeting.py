"""Meeting somebody new.

Somebody LittleBot has never heard before talks with it. They get their answer first, like anyone; then LittleBot asks for
their name, and says why: to remember their voice. When they tell it, they are put on Who's who (the dashboard's Profile
page) together with their voiceprint, and the next time LittleBot knows who is talking. If they'd rather not, nothing is
kept, and it doesn't ask again.

It asks (:meth:`Meeting.question`) only

* while the parent's switch "Recognise family voices" is on (and ``assistant.ask_names``);
* when it is quite sure it is nobody it knows (:data:`littlebot.voices.likeness.NEW`), from at least :data:`ENOUGH_S` of
  their voice: until then it just goes on talking with them, and may ask after a later answer;
* once in a conversation, and never while a game, a video or an alarm is on its mind, it has just asked something else, or
  somebody may need help (``care.worrying``).

What they answer is mostly a name and nothing else, or "no thanks", which :meth:`Meeting.answer` understands by itself
("I'm Sam", "my name is Sam", "it's her dad"). Everything else ("Sam, and that's my brother over there", "guess!", "why do
you ask?") goes to the brain, which knows that LittleBot has asked (:meth:`Meeting.note`) and has a tool for the name
(``remember_person``).

Whoever is on the list already is them (``voices/naming.called``: "Dad" is Ali (dad)). If LittleBot knows the voice of the
one with that name, and this isn't it, it asks whether they are the same; if several are called that, for the whole name.
"This is Sam" may introduce somebody else: LittleBot asks "am I talking with Sam?" instead of taking the voice for Sam's. And
whoever says their name by themselves ("Hi, I'm Tom") is asked whether it may remember their voice.

Names are said by people and written down by speech-to-text, so the first thing LittleBot does with one is to say it:
whoever hears it wrong corrects it. What was kept under the wrong name is taken back then, wherever it was.

Who said "no thanks" is remembered in memory only, by their voiceprint, until LittleBot is restarted; whoever didn't
answer is asked again another time (:class:`Strangers`).
"""

from __future__ import annotations

import contextlib
import dataclasses
import logging
import re
import time
from collections.abc import Callable, Sequence
from typing import Any

import numpy as np

from littlebot.voices.likeness import NEW, Saved, Sketch
from littlebot.voices.naming import NOT_NAMES, Claim, called, claimed, same_words

log = logging.getLogger("littlebot.assistant")

ENOUGH_S = 2.0  # of their voice ("Hey LittleBot" and a short question), before it says it is new
SAME = 1.0  # odds (littlebot/voices/likeness.py): it is a stranger who has been asked before
NOT_SOON_S = 3600.0  # ... and didn't answer: not again for so long
MOST_STRANGERS = 20
# Said right after the answer. Each says openly what the name is for, and ends in the question: then they answer it. (None
# says that they have never met: it may be somebody on Who's who who hasn't recorded their voice.)
QUESTIONS = (
    "By the way, I don't know your voice yet, and I'd like to remember it for next time. What's your name?",
    "Your voice is new to me, and I'd like to know it next time. What's your name?",
    "I'd love to know who I'm talking with, and to remember your voice. What's your name?",
)
AM_I = "Am I talking with {name}? I don't know your voice yet, and I'd like to remember it for next time."
MAY_I = "By the way, {name}, I don't know your voice yet. Shall I remember it for next time?"
AGAIN = "Sorry, I didn't catch the name. What should I call you?"
WHO_ELSE = "Oh, sorry. What's your name, then?"
ARE_YOU = "I know {name} already, but your voice sounds different to me. Are you the {name} I know?"
SEVERAL = "I know more than one {name}. What's your whole name?"
TAKEN = "What else can I call you, then, so that I don't mix the two of you up?"
NICE = ("Nice to meet you, {name}! I'll know your voice next time.",
        "Hi {name}, lovely to meet you! I'll remember your voice.")
KNOWN = "Hi {name}! Now I know your voice too."
BETTER = "Of course, {name}! I'll know your voice better from now on."
RENAMED = "Oh, {name}! Sorry. I'll remember it."
GOT_IT = "I've got it, {name}."
JUST_NICE = "Nice to meet you, {name}!"
ANOTHER_TIME = "Okay, {name}. I'll remember your voice another time."
FULL = ("Nice to meet you, {name}! My list of people is full, though, so I can't remember your voice until a grown-up "
        "makes room on my dashboard.")
FINE = "That's fine, no problem."
MOST = 4  # questions about the name in one conversation; then it is left at that
_LEAD = re.compile(r"(?:(?:hi|hello|hey|oh|okay|ok|yes|yeah|sure|well|so|um+|uh+|er+|no|sorry)[ ,.!]+)*", re.IGNORECASE)
_CALLED = re.compile(r"(?:you can |please |just )*(?:call me|(?:my|the) name(?:'s| is)|(?:i'm|i am) called|"
                     r"(?:they|people|everyone) calls? me|i go by|name's) (?P<name>.+)", re.IGNORECASE)
_IS = re.compile(r"(?:it's|it is|i'm|i am|this is|that's|i said) (?P<name>.+)", re.IGNORECASE)
_AMONG = re.compile(r"(?i:(?:i'm|i am)(?: called)?|my name's|my name is|the name is|(?:you can |just )?call me) "
                    r"(?P<name>[^\W\d_][\w'-]{1,19}(?: [A-Z][\w'-]{1,19})?)")
_AFTER = re.compile(r"(?:,? (?:please|here|by the way|not \S+|what's yours|and you|nice to meet you(?: too)?))+$",
                    re.IGNORECASE)
_WORD = re.compile(r"[^\W\d_][\w'’-]{1,19}")
_SO = r"(?:(?:no|nope|nah|sorry|um+|uh+|oh|well)[ ,.!]*)*"
NO = re.compile(_SO + r"(?:no|nope|nah|no,? thank(?:s| you)|never ?mind|not now|"
                r"not today|maybe later|i(?:'d| would) rather not(?: say)?|i don't want to(?: say| tell you)?|"
                r"(?:it's|that's) (?:private|none of your business)|don't(?: remember (?:me|it|my voice|that))?|"
                r"please don't)(?: (?:thanks|thank you))?[ .!]*", re.IGNORECASE)
# ... to "are you the Ali I know?"
_NOT_ME = re.compile(_SO + r"(?:no|nope|nah|not me|(?:i'm|i am|it's|it is|that's|that is) not(?: me| (?:him|her|them)| the "
                     r"same(?: one| person)?)?|(?:(?:i'm|i am|it's) )?(?:somebody|someone|another|a different)"
                     r"(?: else| one| person)?)[ .!]*", re.IGNORECASE)
_STARTS_NO = re.compile(r"(?:(?:sorry|um+|uh+|oh|well)[ ,.!]*)*(?:no|nope|nah)\b", re.IGNORECASE)
_YES = re.compile(r"(?:(?:oh|well|hi|um+|uh+|ha(?:ha)*)[ ,.!]*)*(?:yes|yeah|yep|yup|sure|correct|right|exactly|indeed|"
                  r"of course|certainly|absolutely|definitely|uh[- ]?huh|mm+[- ]?hmm*|speaking|it is(?: me)?|it's me|i am|"
                  r"(?:that's|that is) (?:me|right|correct|true)|the same(?: one| person)?|you(?:'re| are)(?: right)?)\b"
                  r"(?:[ ,.!]+(?:yes|yeah|sure|right|exactly|of course|it is|it's me|i am|that's (?:me|right)|you are|"
                  r"thanks?|thank you|please|littlebot))*[ ,.!]*", re.IGNORECASE)
# ... to "shall I remember it?"
_AGREES = r"(?:yes|yeah|yep|sure|ok(?:ay)?|please(?: do)?|go ahead|you (?:can|may)|do(?: it| that)?|why not|" \
          r"if you (?:like|want(?: to)?)|(?:that's |it's )?fine|al(?:l )?right|i'd (?:like|love) that|" \
          r"that(?:'d| would) be (?:nice|great|lovely|good|cool)|cool|great)"
_DO = re.compile(rf"(?:(?:oh|well|um+|uh+)[ ,.!]+)*{_AGREES}(?:[ ,.!]+(?:{_AGREES}|then|with me|by me|thanks?|thank you))*"
                 r"[ ,.!]*", re.IGNORECASE)
# LittleBot's own words, when they ask who somebody is. ("What's the name of Santa's red-nosed reindeer?" and "I wear a red
# cape. Who am I?" don't: it was pleased to meet Rudolph.)
_ASKS = re.compile(r"\b(?:your (?:\w+ ){0,2}names?|(?:what|which|an?|the|that) names?(?! (?:of|for|given)\b)|call you|"
                   r"who (?:are you|you are|is this|do i)|(?:talking|speaking|chatting) (?:with|to)|"
                   r"(?:i|me|me to|i can|to) remember (?:you|it)|your voice)\b[^.!?]{0,80}\?", re.IGNORECASE)


@dataclasses.dataclass(frozen=True)
class _About:
    """Whom LittleBot has asked about: "are you the Ali I know?" (``known``: his id on Who's who), "am I talking with Tom?", or
    whether it may remember Tom's voice (``may_i``)."""

    name: str
    known: int | None = None
    may_i: bool = False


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
        return mine is not None and any(x >= SAME for x in Saved(self._asked).odds(mine, voice.seconds))


class Meeting:
    """One conversation's (session.py). ``strangers``: shared by all of them; ``child``: the little one's name."""

    def __init__(self, strangers: Strangers, *, robot_name: str = "LittleBot", child: str | None = None) -> None:
        self.strangers = strangers
        self._robot, self._child = robot_name, child
        self.begin()

    def begin(self) -> None:
        """The conversation begins, or somebody else has it now."""
        self.asked = False  # they were asked in this conversation
        self.waiting = False  # ... and what they say next is the answer
        self.told = ""  # they have said their name, and nothing has come of it yet ("Hi, I'm Tom")
        self._answered = False  # ... when LittleBot had asked for it
        self.maybe = ""  # ... or a name that may be theirs ("this is Tom")
        self.person: dict[str, Any] | None = None  # who was met in this conversation (a Who's who row)
        self._met: dict[str, Any] | None = None  # ... and what was kept (voices.service.meet), should the name be wrong
        self.about: _About | None = None  # whom the question it asks next is about; None: "what's your name?"
        self._are_you: _About | None = None  # ... and the one it has asked last
        self._not_them: set[int] = set()  # they aren't these, although they are called the same
        self._said_no = False  # what they said last to that began with "no"
        self.questions = 0  # about their name, asked in this conversation

    # ------------------------------------------------------------ asking
    def is_new(self, heard: Any, voice: Sketch) -> bool:
        """It is quite sure that nobody LittleBot knows is talking. ``heard``: whose voice it is, as far as it can tell
        (``voices.service.Heard``); ``voice``: all it has heard of it."""
        if self.person is not None or heard is None or heard.match is not None or voice.seconds < ENOUGH_S:
            return False
        return (heard.new if heard.new is not None else float(heard.reason == "nobody")) >= NEW

    def heard(self, text: str, claim: Claim | None) -> None:
        """A turn of theirs, and who it says they are (``voices.naming.claimed``): what LittleBot may ask about later."""
        if self.waiting:  # (``answer``, or the brain, does something about it)
            self.told, self._answered = self.name_among(text), True
        elif claim is not None and not claim.themselves:
            self.maybe = claim.name if claim.somebody else self.maybe  # "this is Tom": it may be somebody else who says so
        elif claim is not None and claim.person is None:
            self.told, self._answered = claim.name, False

    def another_voice(self, name: str) -> None:
        """They say that they are ``name``, who is on the list, with a voice that LittleBot doesn't know as theirs."""
        self.told, self._answered = name, False

    def to_meet(self, heard: Any, voice: Sketch, people: Sequence[dict[str, Any]]) -> str:
        """Their name, if LittleBot goes on with it by itself now (``meet``), or "": it had asked for it, and the brain, which
        got the answer, has done nothing about it; or somebody on the list is called that. ``people``: Who's who."""
        if not self.told or not self.is_new(heard, voice):
            return ""
        return self.told if self._answered or called(self.told, people) and not self.strangers.asked(voice) else ""

    def question(self, heard: Any, voice: Sketch, turn: int = 0) -> str:
        """What to ask after the answer, or ""."""
        if self.asked or not self.is_new(heard, voice) or self.strangers.asked(voice):
            return ""
        self.about = _About(self.told, may_i=True) if self.told else _About(self.maybe) if self.maybe else None
        if self.about is not None:
            return (MAY_I if self.about.may_i else AM_I).format(name=self.about.name)
        return QUESTIONS[turn % len(QUESTIONS)]

    def asks(self, words: str) -> bool:
        """LittleBot's own ``words`` ask them who they are."""
        name = self.about.name if self.about is not None else ""
        return _ASKS.search(words) is not None or \
            bool(name and re.search(rf"\b{re.escape(name)}\b[^.!?]*\?", words, re.IGNORECASE))

    def was_asked(self, voice: Sketch) -> None:
        """They have heard the question (perhaps once more: "I'd just like to know your voice. So, what's your name?")."""
        if not self.asked:
            self.questions, self._are_you, self.told = 1, self.about, ""
            self.strangers.add(voice)
        self.asked = self.waiting = True

    def went_on(self, words: str) -> None:
        """They said something else than their name, and LittleBot has answered that with ``words``: once is enough, unless
        these ask again."""
        self.waiting = self.questions < MOST and self.asks(words)
        self.questions += self.waiting

    def not_now(self) -> None:
        """Somebody may need help: nobody is asked for a name in this conversation any more."""
        self.asked, self.waiting, self.told, self.maybe = True, False, "", ""

    def said_no(self, voice: Sketch, voices: Any = None) -> str:
        """They'd rather not: what LittleBot says to that. Whoever changes their mind after they have told their name is
        forgotten again (``voices``: the voice recognition)."""
        if self._met is not None and voices is not None:
            voices.take_back(self._met)
        self.asked, self.waiting, self.told, self.maybe = True, False, "", ""
        self.person = self._met = self._are_you = None
        self.strangers.add(voice, float("inf"))
        return FINE

    def not_them(self) -> str:
        """They aren't the one LittleBot took them for: what it asks now."""
        known = self._are_you.known if self._are_you is not None else None
        self._are_you, self.told = None, ""
        if known is not None:
            self._not_them.add(known)
        return self._ask_on(WHO_ELSE if known is None else TAKEN) or FINE

    def _ask_on(self, question: str) -> str:
        """Another question about the name, or "" if that were too many."""
        self.waiting = self.questions < MOST
        self.questions += self.waiting
        return question if self.waiting else ""

    # ------------------------------------------------------------ their answer
    def answer(self, text: str, people: Sequence[dict[str, Any]] = ()) -> tuple[str, str] | None:
        """What a turn says to the question, if it says that and nothing else: ("name", "Sam"); ("yes", "Sam"): they are the
        one it asked about; ("else", ""): they aren't; ("no", ""): they'd rather not say; None: that is for the brain.
        ``people``: Who's who."""
        t, name = " ".join(str(text or "").replace("’", "'").split()), self.name_in(text)
        if not name:  # "it's her dad"
            claim = claimed(t, people, robot_name=self._robot, child=self._child) if not re.search(r"[.!?;] ", t) else None
            name = claim.name if claim is not None else ""
        if self._are_you is not None:
            asked, may_i = self._are_you.name, self._are_you.may_i
            the_same, self._said_no = bool(name) and same_words(name, asked), _STARTS_NO.match(t) is not None
            another = re.compile(_SO + r"(?:(?:i'm|i am|it's|it is|that's|that is) )?(?:not(?: (?:that|the|your))?|another|a "
                                 rf"different|the other) {re.escape(asked)}(?: you know)?[ .!]*", re.IGNORECASE)
            if may_i and self.declines(t):
                return "no", ""
            if _NOT_ME.fullmatch(t) or another.fullmatch(t) or the_same and self._said_no:
                return "else", ""
            if _YES.fullmatch(t) or the_same or may_i and _DO.fullmatch(t):
                return "yes", asked
        if not name and self.declines(t):
            return "no", ""
        return ("name", name) if name else None

    def name_in(self, text: str) -> str:
        """The name in a turn that says a name and nothing else ("I'm Sam", "it's Sam Miller"; "Sam" alone, after the
        question, is left to the brain: "Nothing" and "Why" look just like it), or ""."""
        t = " ".join(str(text or "").replace("’", "'").split()).strip(" .!?,")
        t = t[_LEAD.match(t).end():]  # type: ignore[union-attr] - it matches nothing at least
        m = _CALLED.fullmatch(t) or _IS.fullmatch(t)
        return self._name(_AFTER.sub("", m.group("name"))) if m is not None else ""

    def name_among(self, text: str) -> str:
        """The name somebody says together with something else ("I'm Sam from next door", "Hi! My name is Sam and this is
        Leo"), or ""."""
        for part in re.split(r"[.!?;,]+ ?| and | but ", " ".join(str(text or "").replace("’", "'").split())):
            m = _AMONG.match(part, _LEAD.match(part).end())  # type: ignore[union-attr]
            name = self._name(m.group("name")) if m is not None else ""
            if name:
                return name
        return ""

    def _name(self, words: str) -> str:
        """``words`` if they are a name: one to three, capitalised, not "tired" or "Monday"."""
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
        if self.waiting and self._are_you is not None:
            name, known = self._are_you.name, self._are_you.known
            if self._are_you.may_i:
                return (f"you have just asked the person talking, {name}, whether you may remember their voice for next time. If "
                        f"they say yes, call remember_person with \"{name}\" (or the right name, if they correct it) and sure "
                        "true. If they'd rather not, call it with declined true and tell them that's fine. If they talk about "
                        "something else, answer that. Don't ask again")
            why = (f"whether they are the {name} on your list, because their voice sounds different" if known is not None else
                   f"whether you are talking with {name}, because you don't know their voice and would like to remember it")
            return (f"you have just asked the person talking {why}. If they are, call remember_person with \"{name}\" and sure "
                    "true. If they aren't, call it with the name they give you, or ask for it in one short question. If they "
                    "talk about something else, answer that")
        if self.waiting:
            return ("you have just asked the person talking for their name, because you don't know their voice and would "
                    "like to remember it. If they tell you their name (a bare name is one), call remember_person with it "
                    "and greet them by it in one short sentence. If they'd rather not say, call it with declined true "
                    "and tell them that's fine. If they only say whose mum or friend they are, ask once for their own name. "
                    "If they talk about something else, answer that, and don't ask for the name again")
        if self.person is not None:
            return (f"you have only just met {self.person['name']}: if they correct the name (misheard, or another "
                    "spelling), call remember_person with the right one; if they don't want you to remember them after all, "
                    "call it with declined true")
        return ""

    # ------------------------------------------------------------ and what comes of it
    def meet(self, voices: Any, voice: Sketch, name: str, *, role: str = "", child: bool = False, sure: bool | None = None,
             turn: int = 0) -> str:
        """The person talking is called ``name``: they go on Who's who, and their ``voice`` with it (``voices``: the voice
        recognition, None while it is off); or the name they gave a moment ago is put right. ``sure``: they say that they
        are (or aren't) the one LittleBot has asked about; None: that shows by the name. -> what to say."""
        if self.person is not None and same_words(name, self.person["name"]):
            self.waiting = False
            if self._met is not None and self._met["new"] and voices is not None and (role or child):
                with contextlib.suppress(KeyError, ValueError):  # ("Tom from next door", after "I'm Tom")
                    self.person = voices.store.people.update_person(int(self.person["id"]), role=role or None,
                                                                    child=child or None)
            return GOT_IT.format(name=self.person["name"])
        if voices is None or voice.voiceprint is None:
            self.waiting = False
            return JUST_NICE.format(name=name)
        asked, them = self._are_you, None
        if asked is not None and asked.known is not None:
            if sure or sure is None and same_words(name, asked.name) and not self._said_no:
                name, them = asked.name, asked.known
            else:
                self._not_them.add(asked.known)
        result = voices.meet(name, voice.voiceprint, voice.seconds, role=role, child=child, them=them,
                             not_them=self._not_them, wrong=self._met)
        if not result.get("ok"):
            log.info("they told their name; not remembered (%s)", result.get("reason"))
        return self.met(name, result, turn)

    def met(self, name: str, result: dict[str, Any], turn: int = 0) -> str:
        """What to say about the name they gave: ``result`` as from ``voices.service.meet``."""
        reason, person, before = str(result.get("reason") or ""), result.get("person"), self._met
        self.waiting, self._are_you = False, None
        self.asked, self.told, self.maybe = True, "", ""  # (whatever comes of it, "what's your name?" would be odd now)
        if before is not None and not before["new"]:
            self._not_them.add(int(before["person"]["id"]))  # LittleBot had taken them for somebody else on the list
        if result.get("ok"):
            self.person, self._met = person, result
            say = RENAMED if before is not None else NICE[turn % len(NICE)] if result.get("new") else \
                KNOWN if result.get("first", True) else BETTER
            return say.format(name=person["name"])
        if reason in ("same_name", "several", "taken", "full", "child"):
            self.person = self._met = None  # (what was kept for a misheard name was taken back)
        if reason == "same_name":
            said = self._ask_on(ARE_YOU.format(name=person["name"]))
            if said:
                self._are_you = _About(str(person["name"]), int(person["id"]))
        else:
            said = self._ask_on({"several": SEVERAL.format(name=name), "taken": TAKEN, "name": AGAIN}.get(reason, "")) \
                if reason in ("several", "taken", "name") else ""
        return said or (FULL if reason == "full" else JUST_NICE if reason == "child" else ANOTHER_TIME).format(name=name)


def wording(say: str) -> str:
    """How a voice with words of its own is told to say it. A question goes word for word: "yes" is an answer to just that
    ("Are you the Ali I know?")."""
    return f'Say exactly this: "{say}"' if say.endswith("?") else f'Say it like this, in your own words: "{say}"'


TOOL = {
    "name": "remember_person",
    "description": "Remember the person who is talking to you now: their name goes on LittleBot's list of people together "
                   "with their voice, so you know them next time. Call it when they tell you their own name and your "
                   "notes don't say already that you know who is talking (your notes say when you have asked them), or "
                   "when somebody you have only just met corrects the name. Never for somebody they only talk about, and "
                   "never with a guess. Then greet them by the name in one short sentence.",
    "parameters": {"type": "object", "additionalProperties": False, "required": ["name"], "properties": {
        "name": {"type": "string", "description": "their own name, as they want to be called (not \"Leo's mum\"); empty with "
                                                  "declined"},
        "role": {"type": "string", "description": "who they are to the family, only if they said so (\"Ali's friend\", "
                                                  "\"the neighbour\")"},
        "child": {"type": "boolean", "description": "true only if what they said shows that they are a child"},
        "sure": {"type": "boolean", "description": "only when your notes say that you have asked whether they are somebody on "
                                                   "your list: true: they are; false: they only have the same name"},
        "declined": {"type": "boolean", "description": "true: they would rather not say, or don't want to be remembered"}}}}


__all__ = ["AGAIN", "AM_I", "ANOTHER_TIME", "ARE_YOU", "BETTER", "ENOUGH_S", "FINE", "FULL", "GOT_IT", "JUST_NICE", "KNOWN",
           "MAY_I", "NICE", "QUESTIONS", "RENAMED", "SEVERAL", "TAKEN", "TOOL", "WHO_ELSE", "Meeting", "Strangers", "wording"]
