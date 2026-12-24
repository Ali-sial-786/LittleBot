"""Is anything wrong with LittleBot itself, and what can somebody do about it?

A robot that doesn't answer should be able to say why. :class:`Health` looks at everything twice a minute: the
microphone, the speaker, the camera, the screen, the way to the internet, the brain's key or sign-in, the power supply,
the heat, the memory card, the parts that didn't start. What it finds are :class:`Problem` objects, each with what to do
about it in plain words. They are shown on the dashboard's Home page ("LittleBot needs your help"), written to the log
when they begin and when they are over, and told by LittleBot itself when somebody calls it and it can't talk
(littlebot/audio/wakeword.py) or asks whether it is all right (``get_robot_status``, littlebot/chatgpt/tools.py).

What a parent switched off is no problem, and neither is anything in the simulation. Everything is looked up on the
robot itself: nothing is sent anywhere to find out.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import shutil
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Callable, Iterator

from littlebot.core.config import Mode
from littlebot.core.paths import PROJECT_ROOT
from littlebot.core.service import Service, ServiceStatus

log = logging.getLogger("littlebot.health")

BAD, WARN = "bad", "warn"  # LittleBot can't do its job | something works less well
CHANGED = "health.changed"  # {problems: [keys]}
EVERY_S = 30.0
SETTLE_S = 60.0  # just started: devices and the window are still being opened
NOT_THERE = ("disconnected", "unavailable")
HOT_C = 82.0  # a Pi 5 slows itself down from 80-85 degrees
LOW_DISK_BYTES, NO_DISK_BYTES = 1_500_000_000, 300_000_000
FULL_MEMORY_PERCENT = 93.0
LAST_CALL_S = 6 * 3600.0  # a conversation that couldn't start is told about this long
ROUTES = Path("/proc/net/route")
CLOCK_SET = Path("/run/systemd/timesync/synchronized")
UPDATE_MARK, UPDATE_TAKES_S = PROJECT_ROOT / "data" / "updating.json", 1800.0  # scripts/update.py, MARK
# How LittleBot says it itself (fixed lines: they can be recorded in its ChatGPT voice, littlebot/app/spoken_lines.py).
SAY = {
    "power_supply": "I'm not getting enough power. Please check my power supply.",
    "microphone": "I can't hear you: my microphone isn't there. Please check its plug.",
    "internet": "I'm not connected to the internet right now. Could a grown-up check the Wi-Fi?",
    "sign_in": "I can't talk with you yet: a grown-up needs to sign me in on my dashboard.",
    "brain": "I can't think yet: a grown-up needs to set up my brain on my dashboard.",
    "live_voice": "A part of me is missing, so I can't have a conversation. Please ask a grown-up to help.",
    "camera": "I can't see: my camera isn't there. Please check its plug.",
    "last_call": "Something went wrong when I tried to start our conversation. Please try again in a moment.",
    "heat": "I'm very hot. Please check that my fan is turning.",
}


@dataclass(frozen=True)
class Problem:
    key: str
    level: str  # BAD | WARN
    title: str
    fix: str  # what to do about it
    detail: str = ""  # what exactly was found, for whoever looks into it
    page: str = ""  # the dashboard page that helps: "devices", "assistant" ... (home.js, HELP_PAGES)

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class Facts:
    """What :func:`problems` decides on. ``status``: ``LittleBot.status()``."""

    status: dict[str, Any]
    real: bool = True  # on the robot, not in the simulation
    settled: bool = True
    network: bool | None = None  # there is a way out of here; None: can't tell
    disk_free: int | None = None  # bytes
    clock_set: bool | None = None
    own: dict[str, bool] = field(default_factory=dict)  # devices that aren't there because the config says so
    unsaved: str | None = None  # why changed settings can't be kept (littlebot/core/settings.py)
    update_cut_off: bool = False  # scripts/update.py began and never came to its end
    now: float = 0.0

    def part(self, *names: str) -> dict[str, Any]:
        at: Any = self.status
        for name in names:
            at = at.get(name) if isinstance(at, dict) else None
        return at if isinstance(at, dict) else {}

    def allowed(self, what: str) -> bool:
        """Not switched off in Privacy."""
        return self.part("privacy").get(f"{what}_enabled") is not False

    @property
    def voice(self) -> str:
        """Who LittleBot's conversations are with: "assistant" (littlebot/assistant/) or "live" (GPT-Live)."""
        return "assistant" if self.part("assistant").get("pipeline") == "assistant" else "live"


# ---------------------------------------------------------------------------------------------- what can be wrong
def problems(f: Facts) -> list[Problem]:
    """Everything wrong right now, the most important first."""
    found: list[Problem] = []
    for look in (_power_supply, _microphone, _speaker, _internet, _brain, _sign_in, _live_voice, _screen, _camera,
                 _parts, _disk, _unsaved, _wake_word, _ears, _voices, _last_call, _heat, _memory, _copies, _update,
                 _clock):
        try:
            found += look(f)
        except Exception:  # noqa: BLE001 - one check that fails must not hide the others
            log.debug("health: %s failed", look.__name__, exc_info=True)
    return sorted(found, key=lambda p: p.level != BAD)


def _gone(f: Facts, which: str, info: dict[str, Any]) -> bool:
    """A device LittleBot should have isn't there (it is lost, or was never found and a pretend one stands in)."""
    if not f.real or not f.settled or f.own.get(which):
        return False
    return info.get("status") in NOT_THERE or info.get("backend") in ("mock", "null", "none")


def _power_supply(f: Facts) -> Iterator[Problem]:
    flags = f.part("system").get("throttled_flags") or []
    if "under-voltage now" in flags:
        yield Problem("power_supply", BAD, "The power supply is too weak",
                      "Use the official 27 W Raspberry Pi 5 power supply (or check the battery) and a short, thick "
                      "cable. Until then LittleBot may be slow, lose its USB devices or restart by itself.",
                      detail="under-voltage now")
    elif "under-voltage has occurred" in flags:
        yield Problem("power_supply", WARN, "The power dropped too low for a moment",
                      "If it happens again, use the official 27 W Raspberry Pi 5 power supply and a short cable. This "
                      "goes away with the next restart of the Pi.", detail="under-voltage since the Pi started")


def _microphone(f: Facts) -> Iterator[Problem]:
    info = f.part("audio", "microphone")
    if f.allowed("microphone") and _gone(f, "microphone", info):
        yield Problem("microphone", BAD, "LittleBot can't hear",
                      "Check the microphone's USB plug. LittleBot finds it again by itself.",
                      detail=str(info.get("detail") or ""), page="devices")


def _speaker(f: Facts) -> Iterator[Problem]:
    info = f.part("audio", "speaker")
    if _gone(f, "speaker", info):
        yield Problem("speaker", BAD, "LittleBot can't talk",
                      "Check the speaker's USB plug and that it is switched on. LittleBot finds it again by itself.",
                      detail=str(info.get("detail") or ""), page="devices")


def _wants_cloud(f: Facts) -> bool:
    return f.allowed("cloud") and not f.part("privacy").get("offline_mode") and f.status.get("mode") != "offline"


def _internet(f: Facts) -> Iterator[Problem]:
    if f.network is False and _wants_cloud(f):
        yield Problem("internet", BAD, "LittleBot is not connected to the internet",
                      "Check that your router is on and that the robot is in reach of the Wi-Fi. On the robot, "
                      "\"nmtui\" shows and joins networks. Songs, stories and games work without it, conversations "
                      "don't.")


def _brain(f: Facts) -> Iterator[Problem]:
    if f.voice == "assistant" and f.part("assistant").get("can_think") is False and _wants_cloud(f):
        yield Problem("brain", BAD, "LittleBot has nothing to think with",
                      "Put an Anthropic API key on the Keys page, or sign in with ChatGPT on the Assistant page. Without "
                      "one of them LittleBot hears questions and can't answer.", page="keys")


def _sign_in(f: Facts) -> Iterator[Problem]:
    if f.voice == "live" and f.part("live").get("blocked") == "not_signed_in" and _wants_cloud(f):
        yield Problem("sign_in", BAD, "LittleBot isn't signed in to ChatGPT",
                      "Sign in on the Assistant page. Without it LittleBot can't have conversations.",
                      page="assistant")


def _live_voice(f: Facts) -> Iterator[Problem]:
    live = f.part("live")
    if f.voice == "live" and live.get("available") is False and _wants_cloud(f):
        yield Problem("live_voice", BAD, "Live voice isn't installed",
                      "On the robot, run scripts/install_pi.sh again, then restart LittleBot.",
                      detail=str(live.get("blocked_detail") or ""))


def _screen(f: Facts) -> Iterator[Problem]:
    if f.real and f.settled and not f.own.get("screen") and f.part("face").get("display") is False \
            and f.status.get("mode") == Mode.PI.value:
        yield Problem("screen", WARN, "The face isn't on the screen",
                      "Check the screen's cable and power. LittleBot opens its face again by itself when the desktop "
                      "is back.", detail="no window")


def _camera(f: Facts) -> Iterator[Problem]:
    vision = f.part("vision")
    if f.allowed("camera") and f.real and f.settled and not f.own.get("camera") and vision.get("camera") in NOT_THERE:
        yield Problem("camera", WARN, "LittleBot can't see",
                      "Check the camera's USB plug. LittleBot looks for it again by itself. Without a camera, switch "
                      "it off in Privacy and this goes away.",
                      detail=str(vision.get("detail") or ""), page="camera")


def _parts(f: Facts) -> Iterator[Problem]:
    broken = [name for name, s in f.part("services").items() if isinstance(s, dict) and s.get("status") == "failed"]
    if broken:
        yield Problem("parts", BAD, "A part of LittleBot didn't start",
                      "Restart LittleBot. If it stays, run scripts/install_pi.sh again on the robot; the log says why: "
                      "journalctl --user-unit littlebot -n 200", detail=", ".join(sorted(broken)))


def _disk(f: Facts) -> Iterator[Problem]:
    if f.disk_free is None or f.disk_free >= LOW_DISK_BYTES:
        return
    left = f"{f.disk_free / 1e9:.1f} GB left" if f.disk_free >= 1e8 else f"{f.disk_free / 1e6:.0f} MB left"
    yield Problem("disk", BAD if f.disk_free < NO_DISK_BYTES else WARN, "The memory card is nearly full",
                  "Free some space, for example: sudo apt clean; sudo journalctl --vacuum-size=50M. LittleBot can't "
                  "keep settings or make backups on a full card.", detail=left)


def _unsaved(f: Facts) -> Iterator[Problem]:
    if f.unsaved:
        yield Problem("unsaved", BAD, "LittleBot can't keep what you change",
                      "What is changed now (also on the Privacy page) counts only until LittleBot restarts. Restart the "
                      "robot; if it stays, the memory card is full or worn out: download a backup on the Settings page "
                      "and put LittleBot on a new card.", detail=f.unsaved, page="settings")


def _wake_word(f: Facts) -> Iterator[Problem]:
    wake = f.part("wake")
    if wake.get("enabled") and wake.get("unavailable") and f.real and f.allowed("microphone"):
        yield Problem("wake_word", WARN, "\"Hey LittleBot\" doesn't work",
                      str(wake.get("unavailable_detail") or "Run scripts/install_pi.sh again on the robot."),
                      detail=str(wake["unavailable"]), page="assistant")


def _ears(f: Facts) -> Iterator[Problem]:
    why = f.part(f.voice).get("ears_failed")
    if why:
        yield Problem("ears", WARN, "LittleBot hears you less well while it talks",
                      "Its own echo cancelling didn't start in the last conversation, so it used the older way. "
                      "Restart LittleBot; if it stays, run the hearing test on the Audio & devices page.",
                      detail=str(why), page="devices")


def _voices(f: Facts) -> Iterator[Problem]:
    voices = f.part("voices")
    if voices.get("enabled") and voices.get("models_ready") is False and f.real and f.allowed("microphone"):
        yield Problem("voices", WARN, "LittleBot can't tell voices apart",
                      "With several people talking it may listen to the wrong one, and it knows nobody by their voice. "
                      f"{voices.get('models_detail') or 'Run scripts/install_pi.sh again on the robot'}. Or switch "
                      "\"Recognise family voices\" off in Privacy, and this goes away.", page="privacy")


# littlebot/assistant/session.py says it in a word.
CALL_ERRORS = {"no_stt": "no speech-to-text is set up", "stt_failed": "speech-to-text didn't answer",
               "audio": "the microphone or the speaker couldn't be opened"}


def _last_call(f: Facts) -> Iterator[Problem]:
    call = f.part(f.voice, "last_call")
    if not call or call.get("connected") or not call.get("error") or f.network is False:
        return
    if f.now - float(call.get("ended_at") or 0.0) < LAST_CALL_S:
        after = "look at the keys on the Keys page" if f.voice == "assistant" else "sign in to ChatGPT again there"
        yield Problem("last_call", WARN, "The last conversation couldn't start", "Try again: say \"Hey LittleBot\" or "
                      f"start one on the Assistant page. If it stays, {after}, and restart LittleBot.",
                      detail=CALL_ERRORS.get(str(call["error"]), str(call["error"])), page="assistant")


def _heat(f: Facts) -> Iterator[Problem]:
    system = f.part("system")
    temp, flags = system.get("temperature_c"), system.get("throttled_flags") or []
    hot = isinstance(temp, (int, float)) and temp >= HOT_C
    if hot or "soft temperature limit now" in flags:
        yield Problem("heat", WARN, "LittleBot is too hot",
                      "Make sure its fan turns and air can get in and out, and keep it out of the sun. It slows itself "
                      "down until it has cooled off.",
                      detail=f"{temp:.0f} °C" if isinstance(temp, (int, float)) else "")


def _memory(f: Facts) -> Iterator[Problem]:
    used = f.part("system").get("system_memory_percent")
    if f.real and isinstance(used, (int, float)) and used >= FULL_MEMORY_PERCENT:
        yield Problem("memory", WARN, "The robot's memory is nearly full",
                      "Close other programs on the robot (a browser, for example) or restart it.",
                      detail=f"{used:.0f}% in use")


# What littlebot/core/backup.py, heal() did.
_HEALED = {
    "repaired": (WARN, "LittleBot's database was damaged", "It repaired itself, and nothing in it was lost."),
    "copy": (WARN, "LittleBot's database was damaged",
             "It repaired itself. Look through the settings: changes since that copy may be lost."),
    "part": (BAD, "LittleBot's database was damaged",
             "Only a part of it could be kept. Look through all settings, the switches on the Privacy page first: "
             "what was lost is as on the first day."),
    "new": (BAD, "LittleBot had to start as new",
            "Its database was damaged and there was no copy of it. Everything is as on the first day, also the switches "
            "on the Privacy page, the child's profile and the dashboard's password: please set it up again."),
    "stuck": (BAD, "LittleBot's database is damaged",
              "There is no room to repair it. Free some space on the robot, for example: sudo apt clean; sudo "
              "journalctl --vacuum-size=50M. Then restart LittleBot."),
}


def _copies(f: Facts) -> Iterator[Problem]:
    backup = f.part("backup")
    if backup.get("healed"):
        how = str(backup.get("healed_how") or "copy")
        worn = " A power cut does this; a worn memory card too, so if it happens again, replace the card."
        level, title, fix = _HEALED.get(how, _HEALED["copy"])
        yield Problem("healed", level, title, fix + worn, detail=str(backup["healed"]), page="settings")
    if backup.get("failed"):
        yield Problem("backup", WARN, "The daily backup didn't work",
                      "LittleBot tries again by itself. By hand, on the robot: scripts/backup.py",
                      detail=str(backup["failed"]), page="settings")


def _update(f: Facts) -> Iterator[Problem]:
    if f.update_cut_off:
        yield Problem("update", WARN, "The last update was interrupted",
                      "On the robot, run scripts/update.py again: it first puts everything back as it was.",
                      detail="data/logs/update.log")


def _clock(f: Facts) -> Iterator[Problem]:
    if f.clock_set is False and f.settled and f.network is not False:
        yield Problem("clock", WARN, "LittleBot's clock isn't set",
                      "The Pi gets the time from the internet; a router may be blocking that (NTP). Until then "
                      "bedtime, daily limits and timers may be off.")


# ---------------------------------------------------------------------------------------------- looking
def connected(routes: Path = ROUTES) -> bool | None:
    """Whether this computer has a way to other networks (a default route). None: can't tell (not Linux)."""
    try:
        lines = routes.read_text().splitlines()[1:]
    except OSError:
        return None
    return any(len(c) > 3 and c[1] == "00000000" and int(c[3], 16) & 2 for c in map(str.split, lines))


def _update_cut_off(now: float) -> bool:
    try:
        return now - UPDATE_MARK.stat().st_mtime > UPDATE_TAKES_S
    except OSError:
        return False


def _clock_set(flag: Path = CLOCK_SET) -> bool | None:
    """None: something else than systemd-timesyncd keeps the time here."""
    with contextlib.suppress(OSError):
        if flag.parent.is_dir():
            return flag.exists()
    return None


class Health(Service):
    """``ctx.health``: what is wrong with LittleBot right now."""

    name = "health"

    def __init__(self, ctx: Any, *, every_s: float = EVERY_S, network: Callable[[], bool | None] = connected,
                 clock_set: Callable[[], bool | None] = _clock_set, now: Callable[[], float] = time.time) -> None:
        super().__init__()
        self.ctx = ctx
        self._every, self._network, self._clock_set, self._now = every_s, network, clock_set, now
        self._started = now()
        self._task: asyncio.Task[None] | None = None
        self.problems: list[Problem] = []

    async def start(self) -> None:
        self._started = self._now()
        self.set_status(ServiceStatus.RUNNING)
        self._task = asyncio.get_running_loop().create_task(self._watch(), name="health")

    async def stop(self) -> None:
        task, self._task = self._task, None
        if task is not None:
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task
        self.set_status(ServiceStatus.STOPPED)

    async def _watch(self) -> None:
        while True:
            await asyncio.sleep(self._every)
            await asyncio.to_thread(self.look)

    # ------------------------------------------------------------
    def facts(self) -> Facts:
        ctx, cfg = self.ctx, self.ctx.config
        robot = ctx.extras.get("robot")
        status = robot.status() if robot is not None else {}
        free = None
        with contextlib.suppress(OSError):
            free = shutil.disk_usage(cfg.data_path).free
        real = cfg.mode == Mode.PI
        return Facts(status, real=real, settled=self._now() - self._started >= SETTLE_S,
                     network=self._network() if real else None, disk_free=free if real else None,
                     clock_set=self._clock_set() if real else None, now=self._now(),
                     unsaved=ctx.settings.save_again(), update_cut_off=real and _update_cut_off(self._now()),
                     own={"microphone": cfg.audio.microphone.backend in ("mock", "none"),
                          "speaker": cfg.audio.speaker.backend in ("mock", "none"),
                          "camera": cfg.camera.backend in ("mock", "none"), "screen": cfg.display.headless})

    def look(self) -> list[Problem]:
        """Look now. What is new, and what is over, goes to the log and the bus."""
        try:
            found = problems(self.facts())
        except Exception:  # noqa: BLE001 - never a problem of its own
            log.exception("health: looking failed")
            return self.problems
        before, self.problems = {p.key: p for p in self.problems}, found
        after = {p.key: p for p in found}
        for p in found:
            if p.key not in before or before[p.key].level != p.level:
                log.warning("LittleBot needs help: %s%s. %s", p.title, f" ({p.detail})" if p.detail else "", p.fix)
        for key in before.keys() - after.keys():
            log.info("LittleBot is fine again: no longer \"%s\"", before[key].title)
        if before.keys() != after.keys():
            self.ctx.bus.publish(CHANGED, {"problems": [p.key for p in found]}, source="health")
        return found

    def excuse(self) -> str:
        """Why LittleBot can't have a conversation right now, in its own words ("" when nothing is known)."""
        return next((SAY[p.key] for p in self.look() if p.key in _SILENCING), "")

    def status(self) -> dict[str, Any]:
        return {"ok": not self.problems, "problems": [p.as_dict() for p in self.problems]}


_SILENCING = ("internet", "brain", "sign_in", "live_voice", "microphone", "last_call")


def create_service(ctx: Any) -> Health:
    return Health(ctx)


__all__ = ["BAD", "CHANGED", "Facts", "Health", "Problem", "SAY", "WARN", "connected", "create_service", "problems"]
