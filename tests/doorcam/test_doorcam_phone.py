"""The phone's side of the door camera (littlebot/doorcam/phone.py): reading what adb prints (awake, locked, the app
in front, the home screen, the screen's size), the fixed commands, and finding a camera's name to tap."""

from __future__ import annotations

import pytest

from littlebot.doorcam import phone as P

AOSU = "com.glazero.android"
LAUNCHER = "com.sec.android.app.launcher"

ASLEEP_LOCKED = f"""  mWakefulness=Asleep
  mScreenOn=false
  mScreenLocked=true
  mCurrentFocus=Window{{4f1 u0 NotificationShade}}
  topResumedActivity=ActivityRecord{{8c2 u0 {LAUNCHER}/com.android.launcher3.uioverrides.QuickstepLauncher t1}}
home={LAUNCHER}/com.android.launcher3.uioverrides.QuickstepLauncher
"""
IN_WHATSAPP = """  mWakefulness=Awake
  mScreenOn=true
  mScreenLocked=false
  mCurrentFocus=Window{9a u0 com.whatsapp/com.whatsapp.HomeActivity}
    mResumedActivity: ActivityRecord{77 u0 com.whatsapp/.HomeActivity t31}
home=com.google.android.apps.nexuslauncher/.NexusLauncherActivity
"""
OLD_ANDROID = """  mWakefulness=Awake
  mShowingLockscreen=true mShowingDream=false mDreamingLockscreen=false
  mCurrentFocus=Window{1 u0 StatusBar}
"""

HOME_XML = f"""<?xml version='1.0' encoding='UTF-8' standalone='yes' ?><hierarchy rotation="0">
<node index="0" text="Front Door" class="android.widget.TextView" package="com.android.systemui" clickable="true" bounds="[0,0][1080,100]" />
<node index="1" text="" class="android.widget.FrameLayout" package="{AOSU}" clickable="false" bounds="[0,0][1080,2340]">
  <node index="0" text="Devices" class="android.widget.TextView" package="{AOSU}" clickable="false" bounds="[40,120][300,200]" />
  <node index="1" text="" class="android.view.ViewGroup" package="{AOSU}" clickable="true" bounds="[30,300][1050,900]">
    <node index="0" text="Front Door" class="android.widget.TextView" package="{AOSU}" clickable="false" bounds="[60,320][500,380]" />
  </node>
  <node index="2" text="" class="android.view.ViewGroup" package="{AOSU}" clickable="true" bounds="[30,950][1050,1550]">
    <node index="0" text="Backyard Cam" class="android.widget.TextView" package="{AOSU}" clickable="false" bounds="[60,970][500,1030]" />
  </node>
  <node index="3" text="" content-desc="Garage" class="android.widget.ImageView" package="{AOSU}" clickable="false" bounds="[30,1600][330,1900]" />
</node>
</hierarchy>"""


def test_reading_the_phones_state() -> None:
    st = P.parse_state(ASLEEP_LOCKED)
    assert (st.awake, st.locked, st.front, st.home) == (False, True, LAUNCHER, LAUNCHER)
    assert not st.in_use(AOSU)
    st = P.parse_state(IN_WHATSAPP)
    assert (st.awake, st.locked, st.front) == (True, False, "com.whatsapp")
    assert st.home == "com.google.android.apps.nexuslauncher" and st.in_use(AOSU)
    st = P.parse_state(OLD_ANDROID)
    assert (st.awake, st.locked, st.front) == (True, True, "") and not st.in_use(AOSU)
    assert P.parse_state("") == P.PhoneState(awake=None, locked=None, front="", home="")
    on_home = P.parse_state(IN_WHATSAPP.replace("com.whatsapp", "com.google.android.apps.nexuslauncher"))
    assert not on_home.in_use(AOSU)  # its home screen: nobody is in an app
    watching = P.parse_state(IN_WHATSAPP.replace("com.whatsapp", AOSU))
    assert not watching.in_use(AOSU)


def test_the_commands_are_fixed() -> None:
    assert P.launch(AOSU) == ("shell", "monkey", "-p", AOSU, "-c", "android.intent.category.LAUNCHER", "1")
    for bad in ("", "aosu", "com.glazero.android; reboot", "$(reboot).x", "com..x", "1com.x"):
        with pytest.raises(ValueError):
            P.launch(bad)
    assert P.tap(540.7, 600.2) == ("shell", "input", "tap", "541", "600") and P.tap(-3, 5)[3] == "0"
    assert P.STATE[0] == "shell" and "dumpsys power" in P.STATE[1] and "resolve-activity" in P.STATE[1]
    assert P.UI[1].endswith("rm -f /data/local/tmp/littlebot-ui.xml")  # nothing left in the owner's files
    assert P.launched("Events injected: 1\n## Network stats: elapsed time=12ms")
    assert not P.launched("  bash arg: -p\n** No activities found to run, monkey aborted.")
    assert P.parse_size("Physical size: 1440x3120\nOverride size: 1080x2340\n") == (1080, 2340)
    assert P.parse_size("Physical size: 1080x2400\n") == (1080, 2400) and P.parse_size("error") is None


@pytest.mark.parametrize(("name", "spot"), [
    ("Front Door", (540, 600)),  # the card around the name (not the system's "Front Door" above it)
    ("the front door camera", (540, 600)),
    ("backyard", (540, 1250)),
    ("Garage", (180, 1750)),  # a picture described for a screen reader, not tappable itself: its middle
    ("kitchen", None),
    ("", None),
])
def test_finding_a_camera_to_tap(name: str, spot: tuple[int, int] | None) -> None:
    assert P.find_camera(HOME_XML + "\nUI hierchary dumped to: /dev/tty", name, AOSU) == spot


def test_only_the_apps_own_screen_and_safe_xml() -> None:
    assert P.find_camera(HOME_XML, "Front Door", "com.other.app") is None
    assert P.find_camera("ERROR: could not get idle state.", "Front Door", AOSU) is None
    assert P.find_camera(HOME_XML.replace("</hierarchy>", ""), "Front Door", AOSU) is None
    bomb = '<!DOCTYPE x [<!ENTITY a "aaaa">]>' + HOME_XML
    assert P.find_camera(bomb, "Front Door", AOSU) is None
    assert P.find_camera(HOME_XML + " " * (P.MAX_UI_BYTES + 1), "Front Door", AOSU) is None
    assert P.words("The Front-Door's cam") == ["front", "door"]
