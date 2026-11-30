"""Find my phone: "find my phone", "ring Sara's phone", "where's my iPad?", "okay, found it".

Two ways to make a phone ring, the first that can:

* **Apple's Find My** (littlebot/skills/find_my_apple.py; once ``scripts/setup_find_my.py`` signed in): the real
  "Play Sound". An iPhone, iPad, Watch or Mac rings at full volume, on silent too, and Family Sharing covers the
  family's devices. Whose device: the one named for them ("Ali's iPhone"); the only one of its kind otherwise.
* **A loud alert through the ntfy app** (littlebot/skills/push.py; the phone LittleBot already sends heads-ups
  to, set up on the dashboard or with ``scripts/setup_phone.py``): the highest-priority notification, sent again
  every few seconds for ``skills.find_phone_ring_seconds``. Any phone, Android or iPhone, but it is an ordinary
  notification: how loud it is, and whether it sounds on silent, is up to the phone (docs/FIND_PHONE.md says how
  to let it through Do Not Disturb on Android).

Google's Find Hub ("Find My Device") has no way in for a program: there is no public API, and the unofficial
route is unverified for phones and needs a full Google account token on the robot. So an Android phone gets the
loud alert (docs/FIND_PHONE.md has the details).

Whose phone: their words ("my", "Sara's", "dad's": littlebot/capture/recipients.py), else whoever is talking
(voice, else a look with the camera). When nobody can tell and there is more than one phone, LittleBot asks.
Only a device's name is ever said; never where it is.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import re
from typing import Any

from littlebot.skills.base import BOOL, STR, Skill, ToolSpec, err, ok, tool
from littlebot.skills.find_my_apple import AppleDevice, AppleFindMy, AppleUnavailable

log = logging.getLogger("littlebot.skills.find_phone")

ALERT_EVERY_S = 5.0  # the loud alert is sent again this often while it "rings"
ALERT_TITLE = "LittleBot is ringing this phone"
ALERT_TEXT = "Someone at home is looking for it."
# What they are looking for, from their words: Find My's kinds (deviceClass)
KINDS = (("iPhone", ("phone", "iphone", "mobile", "cell", "cellphone")), ("iPad", ("ipad", "tablet")),
         ("Watch", ("watch",)), ("Mac", ("mac", "macbook", "laptop", "imac", "computer")),
         ("Accessory", ("airpods", "earbuds", "headphones")))
APPLE_WHY = {
    "not_installed": "Apple's Find My isn't installed on LittleBot yet (pip install -e '.[findmy]').",
    "signed_out": "LittleBot's sign-in to Apple's Find My has ended: a grown-up runs scripts/setup_find_my.py again.",
    "no_devices": "Apple's Find My shows no devices for that account.",
    "failed": "Apple's Find My didn't answer just now.",
    "offline": "LittleBot is in offline mode.",
    "cloud_off": "cloud communication is switched off in Privacy.",
}


def kind_of(words: str) -> str:
    """Find My's kind for what they asked to find ("my iPad" -> "iPad"); a phone when they didn't say."""
    low = set(re.findall(r"[a-z]+", str(words or "").lower()))
    return next((kind for kind, names in KINDS if low & set(names)), "iPhone")


def _named_for(device: AppleDevice, name: str) -> bool:
    first = str(name or "").split()[0].lower() if str(name or "").split() else ""
    return bool(first) and re.search(rf"\b{re.escape(first)}(?:'s|s)?\b", device.name.lower().replace("’", "'")) \
        is not None


def pick(devices: list[AppleDevice], kind: str, person: str | None, device: str = "") -> list[AppleDevice]:
    """The Apple devices to ring: the one they named (``device``, part of its name); else that person's of this
    kind (named for them); else the only one of this kind. More than one in the result: it isn't clear which."""
    can = [d for d in devices if d.can_ring]
    want = " ".join(str(device or "").lower().replace("’", "'").split())
    if want:
        exact = [d for d in can if d.name.lower().replace("’", "'") == want]
        if exact:
            return exact[:1]
        part = [d for d in can if want in d.name.lower().replace("’", "'")]
        if part:
            return part
    of_kind = [d for d in can if d.kind.lower() == kind.lower()] if kind != "Accessory" else \
        [d for d in can if d.kind.lower() in ("accessory", "airpods") or "airpods" in d.model.lower()]
    if person:
        theirs = [d for d in of_kind if _named_for(d, person)]
        if theirs:
            return theirs
    return of_kind


class FindPhone(Skill):
    name = "find_phone"

    def __init__(self, ctx: Any, *, apple: AppleFindMy | None = None, push: Any = None, **kwargs: Any) -> None:
        super().__init__(ctx, **kwargs)
        self.apple = apple or AppleFindMy(ctx)
        self._push = push
        self._alert: asyncio.Task[Any] | None = None

    # ------------------------------------------------------------ what there is
    def _cfg(self) -> Any:
        return getattr(self.ctx.config, "skills", None)

    @property
    def push(self) -> Any:
        if self._push is None:
            from littlebot.skills.push import Push  # noqa: PLC0415

            self._push = Push(self.ctx)
        return self._push

    def available(self) -> bool:
        if not bool(getattr(self._cfg(), "find_phone", True)):
            return False
        try:
            return self.apple.set_up() or self.push.set_up()
        except Exception:  # noqa: BLE001
            return False

    def tools(self) -> list[ToolSpec]:
        return [tool(
            "find_phone",
            "Make a phone ring loudly so it can be found: 'find my phone', 'ring Sara's phone', 'I can't find my "
            "phone', 'where's my iPad?'. It starts at once; say in a few words that it is ringing. When they found "
            "it ('found it', 'stop ringing'), call it with stop: true.",
            {"whose": {**STR, "description": "Their own words for whose it is: 'my', 'Sara's', 'dad's', 'my "
                                             "wife's'. Leave out when they didn't say."},
             "what": {**STR, "description": "What to find when it isn't a phone: 'iPad', 'watch', 'AirPods', "
                                            "'laptop'."},
             "device": {**STR, "description": "A device's name, only after the tool listed names to choose from."},
             "stop": {**BOOL, "description": "true: they found it; stop ringing."}})]

    def prompt_note(self) -> str:
        return ("Find my phone: for a lost phone, tablet or watch call find_phone straight away (no question "
                "first: the tool works out whose it is, and tells you when it must be asked). Never say where a "
                "device is: you only make it ring.")

    def status(self) -> dict[str, Any]:
        return {**super().status(), "apple": self.apple.status(), "phones": bool(_safe(self.push.set_up))}

    async def stop(self) -> None:
        self._stop_alert()

    # ------------------------------------------------------------ the tool
    async def run(self, name: str, args: dict[str, Any]) -> str:
        args = args if isinstance(args, dict) else {}
        if name != "find_phone":
            return err(f"find_phone has no tool called {str(name)[:40]}")
        if args.get("stop") is True or str(args.get("stop")).lower() == "true":
            had = self._stop_alert()
            return ok("stopped ringing" if had else "nothing of LittleBot's is ringing now (a phone ringing through "
                      "Apple's Find My stops when it is picked up)")
        whose = str(args.get("whose") or "")
        kind = kind_of(f"{args.get('what') or ''}")
        person, why = await self._whose(whose)
        if why == "everyone":
            return err("ringing every phone at once isn't done: ask whose phone to ring")
        tried: list[str] = []
        # 1. Apple's Find My: the real ring
        apple = await self._ring_apple(kind, person, str(args.get("device") or ""), tried)
        if apple is not None:
            return apple
        # 2. the loud alert through the phone's ntfy app (phones only)
        if kind == "iPhone":
            alert = await self._ring_alert(person, why, tried)
            if alert is not None:
                return alert
        if why in ("unknown", "unclear", "me") and person is None:
            return err("it isn't clear whose it is: ask whose phone to ring" + _because(tried))
        thing = "phone" if kind == "iPhone" else kind
        return err(f"LittleBot can't ring {_of(person)} {thing}" + _because(tried) +
                   ". A grown-up can set it up (docs/FIND_PHONE.md)")

    # ------------------------------------------------------------ whose
    def _people(self) -> list[dict[str, Any]]:
        try:
            from littlebot.assistant import people  # noqa: PLC0415

            return people.rows(self.ctx)
        except Exception:  # noqa: BLE001
            return []

    async def _speaker(self) -> Any:
        svc = getattr(self.ctx, "assistant", None)
        ident = getattr(svc, "identify_speaker", None)
        if not callable(ident):
            return None
        try:
            return await ident()
        except Exception:  # noqa: BLE001
            log.debug("find phone: identifying the speaker failed", exc_info=True)
            return None

    async def _whose(self, said: str) -> tuple[dict[str, Any] | None, str]:
        """``(person, kind)``: the Who's who row it is about (None when it can't tell) and the recipients' kind
        ("person", "me", "unknown", "unclear", "everyone")."""
        from littlebot.capture.recipients import target  # noqa: PLC0415

        people = self._people()
        t = target(said, people)
        if t.kind in ("me", "needs_speaker"):
            speaker = await self._speaker()
            if speaker is not None:
                t = target(said, people, speaker_id=int(speaker.person_id))
                if t.kind == "me":  # recognised, but not on the list read here
                    return {"id": int(speaker.person_id), "name": str(speaker.name)}, "person"
        if t.kind == "person" and t.person is not None:
            return t.person, "person"
        return None, ("me" if t.kind == "needs_speaker" else t.kind)

    # ------------------------------------------------------------ Apple's Find My
    async def _ring_apple(self, kind: str, person: dict[str, Any] | None, device: str,
                          tried: list[str]) -> str | None:
        """What to tell the brain when Apple's Find My rang it or needs a choice; None to try the next way."""
        why = self.apple.blocked_reason()
        if why is not None:
            if why != "not_set_up":
                tried.append(APPLE_WHY.get(why, why))
            return None
        try:
            devices = await self.apple.devices()
            found = pick(devices, kind, str(person["name"]) if person else None, device)
            if not found and devices:  # a phone bought since the last look
                devices = await self.apple.devices(fresh=True)
                found = pick(devices, kind, str(person["name"]) if person else None, device)
        except AppleUnavailable as e:
            tried.append(APPLE_WHY.get(e.reason, APPLE_WHY["failed"]))
            return None
        named = bool(person) and any(_named_for(d, str(person["name"])) for d in found)
        if person is not None and not named and not device:
            # none is named for them: never one named for someone else on the list ("Sara's iPhone" for Ali)
            others = [str(p["name"]) for p in self._people() if int(p["id"]) != int(person["id"])]
            found = [d for d in found if not any(_named_for(d, o) for o in others)]
            if found and self._has_alert_phone(person):
                return None  # ... and they have their own phone app: that is surely theirs
        if len(found) > 1:
            names = ", ".join(d.name for d in found[:6])
            return ok(f"more than one fits: {names}. Ask which one, then call find_phone with device = its name")
        if not found:
            return None
        d = found[0]
        try:
            await self.apple.ring(d)
        except AppleUnavailable as e:
            tried.append(APPLE_WHY.get(e.reason, APPLE_WHY["failed"]))
            return None
        late = "" if d.online else " It isn't reachable right now: it rings as soon as it is back online."
        return ok(f"{d.name} is ringing now through Apple's Find My (loud, on silent too).{late} Say it is ringing")

    # ------------------------------------------------------------ the loud alert
    def _has_alert_phone(self, person: dict[str, Any]) -> bool:
        try:
            return int(person["id"]) in set(self.push.person_ids())
        except Exception:  # noqa: BLE001
            return False

    async def _ring_alert(self, person: dict[str, Any] | None, why: str, tried: list[str]) -> str | None:
        push = self.push
        try:
            own = list(push.person_ids())
            family = bool(push.topic())
        except Exception:  # noqa: BLE001
            return None
        if not own and not family:
            return None
        to: int | None
        if person is not None:
            if int(person["id"]) in own:
                to, whose = int(person["id"]), f"{person['name']}'s phone"
            elif family:
                to, whose = int(person["id"]), "the family phone"  # (Push sends theirs to the household's)
            else:
                tried.append(f"{person['name']} has no phone set up with LittleBot")
                return None
        elif len(own) + int(family) == 1:
            to, whose = (own[0] if own else None), "the phone"  # the only phone there is
        else:
            names = [f"{p['name']}'s" for p in self._people() if int(p["id"]) in own] + \
                (["the family phone"] if family else [])
            return ok("it isn't clear whose phone: ask whose (" + ", ".join(names) +
                      "), then call find_phone with whose")
        block = push.blocked_reason(to)
        if block is not None:
            tried.append(APPLE_WHY.get(block, "the phone alert can't be sent now"))
            return None
        if not await self._alert_once(to):
            tried.append("the alert didn't reach the phone" + (f" ({push.last_error})" if push.last_error else ""))
            return None
        self._stop_alert()
        seconds = float(getattr(self._cfg(), "find_phone_ring_seconds", 30) or 0)
        if seconds > ALERT_EVERY_S:
            self._alert = asyncio.ensure_future(self._keep_alerting(to, seconds))
        return ok(f"a loud alert is going to {whose} for about {int(max(seconds, ALERT_EVERY_S))} seconds (through "
                  "its ntfy app: it may stay quiet if the phone is on silent). Say it is ringing, and that it "
                  "may be quiet if the phone is on silent")

    async def _alert_once(self, to: int | None) -> bool:
        return bool(await self.push.send(ALERT_TITLE, ALERT_TEXT, tags=("rotating_light",), priority="urgent", to=to))

    async def _keep_alerting(self, to: int | None, seconds: float) -> None:
        loop = asyncio.get_running_loop()
        until = loop.time() + seconds
        while loop.time() + ALERT_EVERY_S <= until:
            await asyncio.sleep(ALERT_EVERY_S)
            if not await self._alert_once(to):
                return

    def _stop_alert(self) -> bool:
        task, self._alert = self._alert, None
        if task is None or task.done():
            return False
        task.cancel()
        return True


def _of(person: dict[str, Any] | None) -> str:
    return f"{person['name']}'s" if person else "that"


def _because(tried: list[str]) -> str:
    return (" (" + "; ".join(t.rstrip(".") for t in tried) + ")") if tried else ""


def _safe(fn: Any) -> Any:
    with contextlib.suppress(Exception):
        return fn()
    return None


__all__ = ["FindPhone", "kind_of", "pick"]
