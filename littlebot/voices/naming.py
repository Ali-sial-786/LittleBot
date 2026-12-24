"""A grown-up saying who they are in a voice chat: "I'm Ali", "it's Ali", "this is Ali", "I am her dad Ali".

``claimed(text, people)`` looks for a whole sentence that only says who they are (so "I'm tired",
"it's Monday" or "this is Ali's cup" never count) and matches the name (or a role such as "her dad",
when only one person has it) against the people on Who's who. A name that isn't on the list counts
only when it looks like a name (capitalised in the transcript, not a common word).

``called(name, people)``: who on the list may call themselves that. "Sara" is Sara Khan, "Grandma" is Joan (grandma), and
"Sarah" is Sara: speech-to-text writes names as it likes.
"""

from __future__ import annotations

import dataclasses
import re
import unicodedata
from collections.abc import Sequence
from typing import Any

_ROLE_GROUPS = {
    "dad": ("dad", "daddy", "papa", "father", "baba"),
    "mum": ("mum", "mummy", "mom", "mommy", "mama", "mother", "ammi"),
    "grandma": ("grandma", "granny", "gran", "nana", "nan", "grandmother"),
    "grandpa": ("grandpa", "grandad", "granddad", "grandfather"),
    "aunt": ("aunt", "auntie", "aunty"),
    "uncle": ("uncle",),
    "nanny": ("nanny", "babysitter", "childminder"),
    "brother": ("brother",),
    "sister": ("sister",),
}
_ROLE_OF = {w: g for g, words in _ROLE_GROUPS.items() for w in words}
_ROLE_RE = "|".join(sorted((re.escape(w) for w in _ROLE_OF), key=len, reverse=True))
_NAME = r"[^\W\d_][\w'-]{1,19}(?: [^\W\d_][\w'-]{1,19})?"
_POSS = r"(?:her|his|their|your|the baby's|the little one's|[^\W\d_][\w-]{0,19}'s)"
# "This is Sam" may be said of somebody else, and "it's Paris" of anything.
_LEAD = r"(?:(?P<self>(?:it'?s|it is) me,?|i'?m|i am|my name is|you'?re talking to)|" \
        r"(?P<this>this is|here'?s|here is)|it'?s|it is)"
_TAIL = r"(?:,? (?:(?P<tail>here|speaking|talking)|again|now|by the way|back))?"
_TALKS = frozenset(("here", "speaking", "talking"))  # "it's Sam speaking"
_CLAIM = re.compile(
    rf"{_LEAD} (?:(?:(?P<of>{_POSS}) )?(?P<role>{_ROLE_RE})(?:,? (?P<name1>{_NAME}))?|"
    rf"(?P<name2>{_NAME})(?:,? (?:(?P<of2>{_POSS}) )?(?P<role2>{_ROLE_RE}))?){_TAIL}", re.IGNORECASE)
_OUR = frozenset(("", "her", "his", "their", "your", "the baby's", "the little one's"))  # "her dad": the family's
_LEADING = re.compile(r"^(?:(?:hi|hello|hey|oh|okay|ok|yes|yeah|well|so|um+|uh+|littlebot|little bot|lil bot|robot|"
                      r"good morning|good night|good evening|no)[ ,]+)+", re.IGNORECASE)
# Words that can follow "I'm" / "it's" / "this is" at the start of a sentence but aren't names.
NOT_NAMES = frozenset("""
me you him her them us it that this here there back home fine okay ok good great well ready done sorry tired hungry
busy late early sure going coming leaving sleeping awake hot cold happy sad bored back again now today tomorrow
tonight morning afternoon evening night monday tuesday wednesday thursday friday saturday sunday january february
march april may june july august september october november december christmas easter eid diwali halloween birthday
bedtime lunchtime dinnertime teatime time raining sunny snowing cloudy windy lunch dinner breakfast littlebot robot
nobody somebody someone everyone everybody nothing something everything one two three the a an not just only also
really very so too
afghan african albanian algerian american arab argentinian armenian asian australian austrian bangladeshi belgian bengali
bosnian brazilian british bulgarian canadian catholic chilean chinese colombian croatian cuban czech danish dutch egyptian
english estonian ethiopian european filipino finnish french german ghanaian greek hindu hispanic hungarian icelandic indian
indonesian iranian iraqi irish israeli italian jamaican japanese jewish kenyan korean kurdish latina latino latvian lebanese
lithuanian malaysian mexican moroccan muslim nepalese nigerian norwegian pakistani palestinian persian peruvian polish
portuguese protestant punjabi romanian russian scottish serbian sikh slovak somali spanish swedish swiss syrian taiwanese
thai tunisian turkish ukrainian vietnamese welsh vegan vegetarian texan santa batman superman spiderman spider-man
""".split())


@dataclasses.dataclass(frozen=True)
class Claim:
    """Who they said they are: ``person`` (a Who's who row) when on the list, else only ``name``. ``themselves``: they
    can only have meant themselves ("I'm Sam"); "this is Sam" may introduce somebody else. ``somebody``: it is a person's
    name ("this is Sam", or anybody on the list); "it's Paris" may be anything."""

    name: str
    person: dict[str, Any] | None = None
    themselves: bool = True
    somebody: bool = True

    @property
    def known(self) -> bool:
        return self.person is not None


def _sentences(text: str) -> list[str]:
    text = unicodedata.normalize("NFC", str(text or "")).replace("’", "'")
    out = []
    for part in re.split(r"[.!?;]+|,? and (?=(?:i'?m|i am|my name|this is)\b)", text, flags=re.IGNORECASE):
        s = " ".join(part.replace(",", ", ").split()).replace(" ,", ",").strip(" ,")
        s = _LEADING.sub("", s).strip(" ,")
        if s:
            out.append(s)
    return out


def _role_group(role_text: str) -> set[str]:
    words = re.findall(r"[a-z']+", role_text.lower())
    return {_ROLE_OF[w] for w in words if w in _ROLE_OF}


ROLE_OF = _ROLE_OF  # a role word ("mommy") -> its group ("mum"); also littlebot/capture/recipients.py
role_group = _role_group  # a Who's who role ("Amara's grandma") -> its groups ({"grandma"})


def _words(name: Any) -> list[str]:
    """The words of a name, to compare it: no capitals, accents or hyphens ("Zoë-Marie" -> ["zoe", "marie"])."""
    t = unicodedata.normalize("NFKD", str(name or "").replace("’", "'"))
    return re.findall(r"[^\W\d_]+(?:'[^\W\d_]+)*", "".join(c for c in t if not unicodedata.combining(c)).casefold())


def same_words(a: str, b: str) -> bool:
    """The two names are written with the same words."""
    return _words(a) == _words(b)


def _titled(words: list[str]) -> tuple[list[str], str | None]:
    """``(the name itself, the role it begins with)``: ["grandma", "joan"] -> (["joan"], "grandma"); ["grandma"] -> ([],
    "grandma")."""
    group = _ROLE_OF.get(words[0]) if words else None
    return (words[1:], group) if group else (words, None)


_SPELLINGS = tuple((re.compile(a), b) for a, b in (
    ("ph", "f"), (r"(?<!^)(?<![cs])h", ""), ("ck", "k"), (r"c(?=[eiy])", "s"), (r"c(?!h)", "k"), ("(?<!^)z", "s"),
    ("ee|ie|ey|y", "i"), (r"([^aeioul])\1e$", r"\1"), (r"(.)\1", r"\1")))


def _sounds(word: str) -> str:
    """A name the way it sounds, roughly: Sarah is Sara, Jon John, Anne Ann, Aly Ali, Phillip Philip, Muhammad Mohamed."""
    for written, sound in _SPELLINGS:
        word = written.sub(sound, word)
    return word[:-1].replace("e", "a").replace("u", "o") + word[-1:] if len(word) > 5 else word


def called(name: str, people: Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
    """Everybody on the list who may call themselves ``name``. That very name counts first; then the first name, where one
    of the two is no more than that ("Sara" and "Sara Khan"), with or without "Grandma" or "Uncle" before it; then one that
    only sounds like it; then the role ("Dad" is Ali (dad))."""
    want = _words(name)
    if not want:
        return []
    have = [(p, _words(p.get("name"))) for p in people]
    exactly = [p for p, words in have if words == want]
    if exactly:
        return exactly
    mine, group = _titled(want)
    of_role = [p for p, words in have if group and group in _role_group(str(p.get("role") or "")) | {_titled(words)[1]}]
    of_role = [p for p in of_role if len(_words(p.get("role"))) < 2] or of_role  # "Dad" isn't "Ali's dad" if there is a dad
    for spelled in (str, _sounds):
        same = [p for p, words in have if mine and (theirs := _titled(words)[0])
                and (len(mine) == len(theirs) or min(len(mine), len(theirs)) == 1)
                and all(spelled(a) == spelled(b) for a, b in zip(mine, theirs))]
        if same:
            return [p for p in same if p in of_role] or same
    return [] if mine else of_role


def _looks_like_name(word: str, robot_name: str) -> bool:
    """A name LittleBot doesn't know yet: capitalised in the transcript, not a common word, not "Ali's"."""
    w = word.lower()
    return word[:1].isupper() and w not in NOT_NAMES and w != robot_name.lower() and not w.endswith("'s")


def claimed(text: str, people: Sequence[dict[str, Any]], *, robot_name: str = "LittleBot",
            child: str | None = None) -> Claim | None:
    """The person a sentence of ``text`` says is talking, or None. ``people``: rows with ``name`` and ``role``; ``child``: the
    little one's name. "This is Tom, and I'm Leo": Leo."""
    introduced = None
    for sentence in _sentences(text):
        m = _CLAIM.fullmatch(sentence)
        claim = _claim(m, people, robot_name, child) if m is not None else None
        if claim is not None and claim.themselves:
            return claim
        introduced = introduced or claim
    return introduced


def _whose(of: str, role: str, people: Sequence[dict[str, Any]], child: str | None) -> list[dict[str, Any]]:
    """Everybody who may be ``of``'s ``role`` ("her", "dad"). "Amara's mum" is the mum of the family if Amara is its little one,
    or whoever has just that written down; Leo's mum is somebody else, with a voice of her own."""
    from littlebot.vision.faces import is_child  # noqa: PLC0415

    if of in _OUR:
        return called(role, people)
    name, group = _words(of.removesuffix("'s")), _ROLE_OF.get(role)
    just = [p for p in people if group in _role_group(str(p.get("role") or ""))
            and _words(str(p["role"]).replace("’", "'").split("'s")[0]) == name]
    ours = [child, *(p["name"] for p in people if is_child(str(p["name"]), str(p.get("role") or ""), child))]
    return just or (called(role, people) if any(_words(c) == name for c in ours if c) else [])


def _claim(m: re.Match[str], people: Sequence[dict[str, Any]], robot_name: str, child: str | None) -> Claim | None:
    name = (m.group("name1") or m.group("name2") or "").strip()
    role = (m.group("role") or m.group("role2") or "").lower()
    themselves = m.group("self") is not None
    if name:
        first, *second = name.split()
        name = " ".join([first, *[w for w in second if w[0].isupper()]])  # "Sam Jones", not "Sam cooking"
        same = called(name, people)
        if role and len(same) > 1:
            same = [p for p in same if _ROLE_OF.get(role) in _role_group(p.get("role") or "")]
        if len(same) == 1:
            return Claim(same[0]["name"], same[0], themselves)
        if same:
            return None  # two people of that name: LittleBot can't tell which
        if _looks_like_name(first, robot_name):
            talks = m.group("tail") or _TALKS & {w.lower() for w in second}
            return Claim(name, None, themselves, any((themselves, m.group("this"), talks, role)))
    same = _whose((m.group("of") or m.group("of2") or "").lower(), role, people, child) if role else []
    return Claim(same[0]["name"], same[0], themselves) if len(same) == 1 else None


__all__ = ["NOT_NAMES", "ROLE_OF", "Claim", "called", "claimed", "role_group", "same_words"]
