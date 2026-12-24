# Find my phone

"Hey LittleBot, find my phone." "Ring Sara's phone." "Where's my iPad?" "Found it."

LittleBot makes the phone ring; it never says where a device is. There are two ways, and it uses the first that
can (`littlebot/skills/find_phone.py`):

| | What rings | How loud | Set-up |
|---|---|---|---|
| **Apple's Find My** | iPhone, iPad, Watch, Mac, AirPods; the family's too with Family Sharing | Apple's own "Play Sound": full volume, on silent too | sign in once (below) |
| **A loud alert** | any phone with the free ntfy app, Android or iPhone | an ordinary notification, sent again every 5 s for 30 s; up to the phone's settings | the phone LittleBot already sends heads-ups to |

> **Status.** Written against the library's current code and tested with stand-ins (2026-11-30). **Not yet
> tried with a real Apple account or on the robot.** `scripts/setup_find_my.py` ends by ringing a device of
> your choice, which is the real test.

## Google's Find Hub ("Find My Device"): not possible

Google has no way in for a program:

* there is no public API for Find Hub's "Play sound" (it is only in Google's own app, website and speakers);
* the unofficial route (`GoogleFindMyTools`, reverse-engineered) says of itself that it is very experimental, is
  only reported to ring trackers, not phones, and needs a token that is good for the whole Google account
  kept on the robot. Google may revoke it at any time. It is also GPL-3.0 code that can't be copied in here.

So an **Android phone gets the loud alert** (next section). Google's own ways still work beside LittleBot:
[google.com/android/find](https://www.google.com/android/find) rings a phone for five minutes at full volume, on
silent too, and so does "Hey Google, find my phone" on a Nest speaker.

## The loud alert (any phone)

It goes to the phone a person set up for LittleBot's heads-ups: dashboard → Assistant → "Calendars and phones",
or `scripts/setup_phone.py --person NAME` (docs/CALENDAR.md, "Your phone"). Each grown-up with their own phone
gets their own; "find my phone" then rings the phone of whoever is talking.

It is ntfy's highest priority ("max"): a long vibration and the notification sound, repeated for
`skills.find_phone_ring_seconds` (30). "Found it" or "stop ringing" stops it.

Make it loud on **Android** (once, on the phone): ntfy app → Settings → Notifications → the **Max priority**
channel:

* choose a long, loud **sound**;
* turn on **Override Do Not Disturb**.

A phone whose ringer is switched to silent or vibrate may still stay quiet: Android decides that, not the app.
On an **iPhone** the ntfy app can't sound through the silent switch or a Focus at all, which is why iPhones use
Find My.

## Apple's Find My (iPhone)

Once, on the robot (over ssh use `-t`, because it asks questions):

```bash
cd ~/LittleBot && .venv/bin/pip install -e '.[findmy]'
.venv/bin/python scripts/setup_find_my.py
```

It asks for your Apple ID, its password (hidden) and the six-digit code Apple shows on your devices, lists what
it can ring, and rings one to try. No restart is needed.

* **Whose phone**: the device named for the person ("Ali's iPhone" for Ali; the name is in the iPhone's
  Settings → General → About). When no device is named for them, the only one of its kind rings; when several
  fit, LittleBot asks which. It never rings a device named for someone else on Who's who.
* **Family Sharing**: Find My lists the family's devices under the organiser's account, so one sign-in can cover
  everyone.
* **Not reachable**: the phone rings as soon as it is back online; LittleBot says so.

What is kept, in `data/icloud/` (readable only by the robot's user):

* the Apple ID;
* the session Apple gave after the sign-in. **It is as good as being signed in to icloud.com** (Find My, and
  whatever else the account shows there), so anyone who can read the robot's data folder could use it. It is
  never logged, shown on the dashboard or sent anywhere but to Apple.

**The password is never kept.** Apple ends the session after a while (about two months): LittleBot then says its
sign-in has ended, and you run the script again. An app-specific password doesn't work for Find My. With
Advanced Data Protection on, Apple asks on your iPhone to allow web access first.

To sign out: `.venv/bin/python scripts/setup_find_my.py --remove` (the folder is deleted). Other commands:
`--list` (what it can ring), `--ring "Ali's iPhone"`.

This uses [pyicloud](https://github.com/timlaing/pyicloud) (MIT), the library Home Assistant's iCloud integration
uses. It signs in the way icloud.com does; Apple has no official API for it, so a change at Apple can break it
until the library is updated (`pip install -U pyicloud`).

## Settings (`skills:` in config/local.yaml)

| Key | Default | Meaning |
|---|---|---|
| `find_phone` | `true` | the skill; without a Find My sign-in and without any phone set up it isn't offered |
| `find_phone_ring_seconds` | `30` | how long the loud alert keeps being sent (every 5 s); 0: once |

Nothing is sent in offline mode or while cloud communication is off in Privacy.

## Troubleshooting

| What LittleBot says | Meaning |
|---|---|
| "my sign-in to Apple's Find My has ended" | run `scripts/setup_find_my.py` again |
| it asks "whose phone?" | it didn't recognise who is talking: say "ring Ali's phone", or see docs/ASSISTANT.md, "Who is talking" |
| it asks which device | several fit: say the device's name |
| "it may be quiet if the phone is on silent" | that phone has no Find My: it got the loud alert |
