"""The Android phone with the Aosu app, worked with adb: is it awake, locked, what is in front; waking it, opening the
app, tapping a camera's name on its screen, and putting it back.

Only fixed commands go to the phone's shell: no word from a notification, the voice or the dashboard is ever put in
one (a camera's name is only looked for in what the phone sends back). The app's package name comes from the config
and is checked (``PACKAGE_RE``); a tap is two whole numbers. Only what the app itself shows is ever tapped (the
``package`` of each thing on the screen), never a system dialog, a notification or another app.

What the phone prints (AOSP Android 10-16; Samsung's One UI the same)::

    dumpsys power                 mWakefulness=Awake            (Asleep / Dozing: the screen is off or always-on)
    dumpsys deviceidle            mScreenOn=true  mScreenLocked=false
    dumpsys window                mCurrentFocus=Window{1a2b u0 com.glazero.android/com.glazero.android.MainActivity}
                                  mShowingLockscreen=true / mDreamingLockscreen=true   (older Androids)
    dumpsys activity activities   topResumedActivity=ActivityRecord{3c4d u0 com.glazero.android/.Live t42}
                                  mKeyguardShowing=true
    cmd package resolve-activity --brief -a android.intent.action.MAIN -c android.intent.category.HOME
                                  ... its last line: com.sec.android.app.launcher/com.android.launcher3.Launcher
                                  (the home screen's app: a phone on its home screen isn't "in use")
    wm size                      Physical size: 1440x3120   (and "Override size: 1080x2340" when it was lowered)
    monkey -p <app> -c android.intent.category.LAUNCHER 1   opens the app's own start screen; "No activities found
                                  to run, monkey aborted." = the app isn't on the phone
    uiautomator dump <file>       what is on the screen, as XML: <node text="Front Door" package="..."
                                  clickable="true" bounds="[42,560][1038,1210]" ...>

Aosu's own screens are not known here (no Aosu phone was at hand): its start screen is expected to list the cameras
by name, and tapping one to open its live view. ``door_camera.taps`` is the fallback when no name is found.
"""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from typing import Any

AOSU_PACKAGE = "com.glazero.android"  # Google Play "aosu" by AosuLife
PACKAGE_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_]*(\.[A-Za-z][A-Za-z0-9_]*)+$")
MAX_UI_BYTES = 2 * 1024 * 1024
UI_FILE = "/data/local/tmp/littlebot-ui.xml"  # the shell's own folder on the phone (not the owner's files)

# One fixed command: whether the phone is awake and locked, and which app is in front.
STATE_SHELL = ("dumpsys power | grep -E 'mWakefulness='; dumpsys deviceidle | grep -E 'mScreenOn=|mScreenLocked='; "
               "dumpsys window | grep -E 'mCurrentFocus=|mShowingLockscreen=|mDreamingLockscreen='; "
               "dumpsys activity activities | grep -E 'ResumedActivity|mKeyguardShowing='; "
               "echo home=$(cmd package resolve-activity --brief -a android.intent.action.MAIN "
               "-c android.intent.category.HOME | tail -n 1)")
UI_SHELL = f"uiautomator dump {UI_FILE} >/dev/null 2>&1 && cat {UI_FILE}; rm -f {UI_FILE}"

WAKE = ("shell", "input", "keyevent", "KEYCODE_WAKEUP")  # nothing happens if it's awake already
SLEEP = ("shell", "input", "keyevent", "KEYCODE_SLEEP")
HOME = ("shell", "input", "keyevent", "KEYCODE_HOME")
DISMISS = ("shell", "wm", "dismiss-keyguard")  # only opens a lock screen with no PIN, pattern or fingerprint
SIZE = ("shell", "wm", "size")
STATE = ("shell", STATE_SHELL)
UI = ("shell", UI_SHELL)

WAKEFULNESS_RE = re.compile(r"\bmWakefulness=(\w+)")
SCREEN_ON_RE = re.compile(r"\bmScreenOn=(true|false)\b")
# Most sure first: the screen-lock state Android keeps for itself, then the older and the other markers.
LOCK_RES = tuple(re.compile(rf"\b{name}[=:]\s*(true|false)\b") for name in (
    "mScreenLocked", "mKeyguardShowing", "mShowingLockscreen", "mDreamingLockscreen"))
RESUMED_RE = re.compile(r"ResumedActivity[:=]?\s*ActivityRecord\{\S+ u\d+ ([A-Za-z][\w.]*)/")
FOCUS_RE = re.compile(r"mCurrentFocus=Window\{\S+ u\d+ ([A-Za-z][\w.]*)/")
HOME_RE = re.compile(r"^home=([A-Za-z][\w.]*)/", re.M)
SIZE_RE = re.compile(r"(Physical|Override) size:\s*(\d{2,5})x(\d{2,5})")
BOUNDS_RE = re.compile(r"^\[(-?\d+),(-?\d+)\]\[(-?\d+),(-?\d+)\]$")
SKIP_WORDS = {"the", "a", "my", "our", "camera", "cam", "aosu", "s"}


@dataclass
class PhoneState:
    awake: bool | None  # None: the phone didn't say
    locked: bool | None
    front: str  # the package of the app in front, "" if none could be told (the lock screen, the shade)
    home: str = ""  # the home screen's app ("" if the phone didn't say)

    def in_use(self, app: str) -> bool:
        """Someone seems to be using the phone: awake, not locked, and an app in front that is neither ``app``
        nor the home screen."""
        return bool(self.awake) and self.locked is not True and bool(self.front) and \
            self.front not in (app, self.home)


def parse_state(output: str) -> PhoneState:
    """``STATE_SHELL``'s output -> whether it's awake, locked, the app in front and the home screen's app."""
    text = output or ""
    awake: bool | None = None
    m = WAKEFULNESS_RE.search(text)
    if m is not None:
        awake = m.group(1).lower() == "awake"
    else:
        m = SCREEN_ON_RE.search(text)
        awake = None if m is None else m.group(1) == "true"
    locked: bool | None = None
    for pattern in LOCK_RES:
        m = pattern.search(text)
        if m is not None:
            locked = m.group(1) == "true"
            break
    m = RESUMED_RE.search(text) or FOCUS_RE.search(text)
    home = HOME_RE.search(text)
    return PhoneState(awake=awake, locked=locked, front=m.group(1) if m is not None else "",
                      home=home.group(1) if home is not None else "")


def launch(package: str) -> tuple[str, ...]:
    """The command that opens ``package``'s start screen (its launcher icon)."""
    if not PACKAGE_RE.match(package or ""):
        raise ValueError("not an app's package name")
    return ("shell", "monkey", "-p", package, "-c", "android.intent.category.LAUNCHER", "1")


def launched(output: str) -> bool:
    """Whether ``launch`` opened the app (False: it isn't on the phone)."""
    low = (output or "").lower()
    return "no activities found" not in low and "monkey aborted" not in low and "error" not in low


def tap(x: float, y: float) -> tuple[str, ...]:
    return ("shell", "input", "tap", str(max(0, round(x))), str(max(0, round(y))))


def parse_size(output: str) -> tuple[int, int] | None:
    """``wm size`` -> (width, height) of what apps draw on (the lowered resolution if there is one)."""
    sizes = {kind: (int(w), int(h)) for kind, w, h in SIZE_RE.findall(output or "")}
    return sizes.get("Override") or sizes.get("Physical")


def words(text: Any) -> list[str]:
    """A camera's name as plain words, for matching ("Front Door" ~ "the front door camera")."""
    got = re.findall(r"[a-z0-9]+", str(text or "").lower().replace("'s", ""))
    return [w for w in got if w not in SKIP_WORDS]


def _bounds(node: ET.Element) -> tuple[int, int, int, int] | None:
    m = BOUNDS_RE.match(node.get("bounds") or "")
    if m is None:
        return None
    x1, y1, x2, y2 = (int(v) for v in m.groups())
    return (x1, y1, x2, y2) if x2 > x1 and y2 > y1 else None


def _score(want: list[str], label: str) -> int:
    have = words(label)
    if not have or not want:
        return 0
    if have == want:
        return 3
    if set(want) <= set(have) or set(have) <= set(want):
        return 2
    return 1 if set(want) & set(have) else 0


def find_camera(xml_text: str, name: str, package: str) -> tuple[int, int] | None:
    """Where to tap to open the camera called ``name`` on the app's screen (``uiautomator dump``'s XML), or None.

    The thing whose text (or its description for a screen reader) matches the name best, inside ``package``
    only; the tap goes to the middle of the smallest tappable thing around it (a camera's card), else to the
    middle of the name itself."""
    want = words(name)
    text = xml_text or ""
    if not want or len(text) > MAX_UI_BYTES or "<!DOCTYPE" in text or "<!ENTITY" in text:
        return None
    start, end = text.find("<hierarchy"), text.rfind("</hierarchy>")
    if start < 0 or end < start:
        return None
    try:
        root = ET.fromstring(text[start:end + len("</hierarchy>")])
    except ET.ParseError:
        return None
    parent = {child: node for node in root.iter() for child in node}
    best: tuple[int, ET.Element] | None = None
    for node in root.iter("node"):
        if node.get("package") != package:
            continue
        score = max(_score(want, node.get("text") or ""), _score(want, node.get("content-desc") or ""))
        if score and (best is None or score > best[0]):
            best = (score, node)
    if best is None:
        return None
    cur: ET.Element | None = best[1]
    target = None
    while cur is not None and cur.get("package") == package:
        if cur.get("clickable") == "true" and _bounds(cur) is not None:
            target = cur
            break
        cur = parent.get(cur)
    box = _bounds(target if target is not None else best[1])
    if box is None:
        return None
    return (box[0] + box[2]) // 2, (box[1] + box[3]) // 2


__all__ = ["AOSU_PACKAGE", "DISMISS", "HOME", "PACKAGE_RE", "SIZE", "SLEEP", "STATE", "UI", "WAKE", "PhoneState",
           "find_camera", "launch", "launched", "parse_size", "parse_state", "tap", "words"]
