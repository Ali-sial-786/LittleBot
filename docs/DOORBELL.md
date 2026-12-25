# Doorbell and camera alerts

When the doorbell rings or a camera sees someone or a package, LittleBot plays a chime, says it out loud and shows it
on its screen:

* "Someone rang the doorbell at the front door."
* "Someone's at the front door."
* "A package was left at the front door."
* "The backyard camera saw someone."

Later you can ask "Who was at the door?" or "Did a package come?": LittleBot remembers the last 20 alerts (in memory
only, until it restarts).

It can also show the camera's **live video** on its screen, when you ask ("show me the front door") or by itself when
the doorbell rings: see [The door camera on LittleBot's screen](#the-door-camera-on-littlebots-screen).

> **Status.** Tested with fake notifications on the PC. **Not yet tried with a real Aosu doorbell or phone.**

## How it works

Aosu doorbells and cameras can't be reached directly: there is no Aosu API, no video stream (RTSP/ONVIF) and no
Home Assistant add-on. The only thing the Aosu app gets is a notification on your phone. So LittleBot has a small,
secret web address on your home Wi-Fi, and something that sees the alert calls it:

* **an Android phone** that has the Aosu app passes each Aosu notification on (with MacroDroid, or with the Home
  Assistant app);
* **Home Assistant** calls it for a doorbell it already knows (Nest, Eufy, Ring, Reolink ...).

The address looks like this (yours is on the dashboard):

    http://192.168.1.20:8765/hooks/doorbell/Xy3...43 random letters...q9

Only **events** come in: what happened and which camera. No video and no pictures. For the video itself, LittleBot
opens the camera on a paired Android phone ([below](#the-door-camera-on-littlebots-screen)), or the Aosu app could
run in Android on the robot (docs/ANDROID_ON_PI.md). Neither has been tried yet.

## 0. First: let the phone reach LittleBot

The phone (or Home Assistant) has to reach LittleBot on the home Wi-Fi, so the dashboard's LAN access must be on. Add
this to `config/local.yaml` on the robot and restart LittleBot (or start it with `--lan`):

```yaml
dashboard:
  lan_access: true
```

Then open the dashboard: **Assistant → Doorbell and cameras**. The address is there, with **Copy**, **Send a test**
and **New address**. Press **Send a test**: LittleBot should say "This is a test. Someone rang the doorbell."

## 1. Aosu with an Android phone and MacroDroid (the simplest)

You need an Android phone with the Aosu app signed in that stays at home on the Wi-Fi. An old phone left plugged in
works well. MacroDroid is free (up to 5 macros).

1. Install **MacroDroid** from the Play Store. Open it and give it notification access when it asks.
2. **Add macro** → trigger **Notification → Notification Received**. Choose **Select application(s)** →
   **aosu**, and **Any content**.
3. Action **Connectivity → HTTP Request**:
   * Method **POST**, URL: the address from the dashboard.
   * Body / content: type **application/json**, and this text:

     ```json
     {"title":"[notification_title]","text":"[notification]","app":"aosu"}
     ```

     The words in square brackets are MacroDroid's "magic text" for the notification's title and its text. The names
     can differ between MacroDroid versions: tap the magic-text button (**...**) in the body box and pick
     "notification title" and "notification text" so they are right for yours. Plain text works too: LittleBot reads
     JSON, a form or just the words.
4. Save the macro and ring the doorbell.

LittleBot reads the notification's words: "Someone is at your Front Door" becomes "Someone's at the front door", "Your
doorbell is ringing" becomes a ring, "Motion detected by Backyard" becomes movement at the backyard camera, "A package
was detected" a package.

## 2. Aosu with an Android phone and the Home Assistant app

If you already use Home Assistant, its Companion app on the Android phone with Aosu can pass the notifications on.

1. In the Companion app: **Settings → Companion app → Manage sensors → Last notification**. Turn it on and add the
   Aosu app to its **allow list** (otherwise it sees every app's notifications).
2. In Home Assistant's `configuration.yaml` (restart Home Assistant after):

   ```yaml
   rest_command:
     littlebot_door:
       url: "http://192.168.1.20:8765/hooks/doorbell/YOUR-SECRET"   # the address from the dashboard
       method: POST
       content_type: "application/json"
       payload: >-
         {"event": {{ event | default('') | to_json }}, "camera": {{ camera | default('') | to_json }},
          "title": {{ title | default('') | to_json }}, "text": {{ text | default('') | to_json }}}
   ```

3. An automation (change `sensor.my_phone_last_notification` to your phone's sensor; Settings → Devices → your phone):

   ```yaml
   automation:
     - alias: "Aosu to LittleBot"
       trigger:
         - platform: state
           entity_id: sensor.my_phone_last_notification
       condition:
         - "{{ 'aosu' in (trigger.to_state.attributes.package | default('')) }}"
       action:
         - service: rest_command.littlebot_door
           data:
             title: "{{ trigger.to_state.attributes['android.title'] | default('') }}"
             text: "{{ trigger.to_state.state }}"
   ```

   Check the sensor's attributes once (Developer tools → States) to see Aosu's package name and the title attribute on
   your phone.

## 3. Home Assistant with Nest, Eufy, Ring or another doorbell

For a doorbell or camera Home Assistant already knows, add the `rest_command` above and one automation for each thing
to say. Pick your own entities in the triggers (the names below are examples):

```yaml
automation:
  - alias: "Doorbell to LittleBot"
    trigger:
      - platform: state
        entity_id: binary_sensor.front_door_ding     # your doorbell's press
        to: "on"
    action:
      - service: rest_command.littlebot_door
        data:
          event: doorbell
          camera: Front Door
  - alias: "Package to LittleBot"
    trigger:
      - platform: state
        entity_id: binary_sensor.front_door_package  # your camera's package (or person) sensor
        to: "on"
    action:
      - service: rest_command.littlebot_door
        data:
          event: package        # or person, motion, vehicle, animal
          camera: Front Door
```

Newer Ring and Nest set-ups give an event entity (for example `event.front_door_ding`) instead: trigger on any change
of its state. Anything else that can send a web request can use the address too:

```sh
curl -X POST -H "Content-Type: application/json" -d '{"event":"doorbell","camera":"Front Door"}' \
     http://192.168.1.20:8765/hooks/doorbell/YOUR-SECRET
```

It answers `{"ok": true, "said": true}` (or `"said": false` when it kept quiet, see below).

## iPhone?

An iPhone doesn't let any app read another app's notifications, so it can't pass Aosu's alerts on. For Aosu you need
an Android phone at home (an old one on the Wi-Fi works), or Home Assistant with a doorbell it supports.

## What is said, and when

| Setting | Default | Change it |
|---|---|---|
| What is said out loud | doorbell presses, a person, a package | "Stop telling me about people", "Tell me about cars too", or the switches on the dashboard |
| Movement, cars, animals | not said | "Tell me about motion too" |
| A doorbell press at night | said | "Don't tell me about the doorbell at night" |
| Door alerts | on | "Stop the door alerts" |

* **Quiet hours** are the heads-ups' ones (9:30 pm to 7 am to start with: "don't speak up after 9"). Then, and while
  LittleBot sleeps, only a doorbell press is said.
* While a video plays or you are talking to LittleBot, a ring, a person or a package is still said; movement, cars and
  animals are not.
* The same thing from the same camera is said at most once every 30 seconds for a ring and every 3 minutes for the
  rest, and never more than 30 alerts a minute (a camera that keeps firing doesn't flood the room).

## Privacy and the secret address

* Nothing leaves LittleBot: the alert comes from your phone or Home Assistant over your home Wi-Fi and stays on the
  robot. What the notification said is never logged (only "person at Front Door") and is kept only in memory.
* The address works like a password: anyone on your Wi-Fi who knows it can make LittleBot say "someone's at the
  door". Don't share it, and never forward LittleBot's port on your router. It is kept in `data/doorbell_hook_token`
  (only readable by LittleBot's user).
* **New address** on the dashboard makes a new secret at once: the old address stops working, so put the new one in
  MacroDroid or Home Assistant.
* A wrong address just gets "Not Found", like any page that doesn't exist.
* What a notification says is only read for a few words (ring, someone, package ...) and a camera name. It is never
  taken as a request to LittleBot.

## Limits

* The alert itself has no video and no pictures: only what happened and which camera (the door camera view below
  opens the live video on the phone instead).
* It works only while the phone or Home Assistant can reach LittleBot on the home Wi-Fi, and only as fast as the Aosu
  notification reaches the phone (usually a second or two).
* LittleBot's guess of the camera's name comes from the notification's words. If it guesses wrong, send `camera`
  yourself (Home Assistant), or name your cameras simply in the Aosu app ("Front Door", "Backyard").
* Switch the whole thing off in `config/local.yaml` with `skills: {doorbell: false}`.

## The door camera on LittleBot's screen

LittleBot can show the Aosu camera's live video full screen:

* **By voice:** "Hey LittleBot, show me the front door", "switch to the doorbell camera", "show the backyard
  camera". "Close the door camera" (or "stop") closes it.
* **On the dashboard:** Assistant → **Door camera** → **Show the door camera now**.
* **On the robot's screen:** hold a finger on it for 3 seconds, then **Apps**, **Door camera**, **Show** (**Close**
  while it is on). The **Door alerts** switch is in the same panel, under Settings.
* **By itself:** when the doorbell rings or the camera sees someone or a package, and LittleBot says so, it shows
  that camera for 45 seconds.

> **Status.** Tested on the PC with a pretend phone (fake adb and scrcpy). **Not yet tried with a real phone or the
> Aosu app:** see [What isn't known yet](#what-isnt-known-yet), and try the 30-second check there first.

### Why it goes through a phone

Aosu has no video stream that anything but its own app can read. Aosu's staff wrote in January 2026 that its battery
cameras have no ONVIF, RTSP or NAS/NVR support, and that the video is "accessible only through the encrypted aosu
App or your local aosuBase"
([Aosu community](https://community.aosulife.com/t/2k-wi-fi-camera-home-assistant-integration/5826)). Home Assistant
users found no integration, and tries with Scrypted, Agent DVR and ONVIF failed
([1](https://community.home-assistant.io/t/aosu-camra-intergration/941253),
[2](https://community.home-assistant.io/t/aosu-cameras/918662)). No community project (Home Assistant, go2rtc,
Scrypted, Frigate) reads Aosu cameras. Aosu's live view also works on a Google Nest Hub or with Alexa, but neither
lets another device take the stream.

So LittleBot uses the Android phone that has the Aosu app: it opens the camera's live view there and shows that
phone's screen, the same way as [phone mirroring](MIRRORING.md) (adb over the Wi-Fi and scrcpy). The video goes from
the Aosu app on the phone to LittleBot over your Wi-Fi, and nowhere else.

### What you need (once)

1. **An Android phone with the Aosu app**, signed in, that stays at home on the Wi-Fi. The phone that passes Aosu's
   alerts on (MacroDroid, above) is the right one. An old phone left plugged in is best: LittleBot opens the app on
   it, so a phone in someone's pocket is the wrong place.
2. **No screen lock on that phone** (Settings → Lock screen → Screen lock type → **Swipe** or **None**), or let it
   stay unlocked at home (Settings → Security → **Extend Unlock**, called Smart Lock on older phones → Trusted
   places). LittleBot can't type a PIN, a pattern or a fingerprint, and never keeps one. When the phone is locked,
   LittleBot says so and puts the phone back to sleep.
3. **Phone mirroring for Android, with that phone paired:** [MIRRORING.md](MIRRORING.md) (install adb and scrcpy
   with `bash scripts/setup_mirroring.sh`, then pair the phone on the dashboard). Leave **Wireless debugging** on.
   In Developer options also switch on **Disable adb authorization timeout**, or the pairing runs out after 7 days
   without use.
4. **On the dashboard:** Assistant → **Door camera**: switch on **Allow the door camera** (it starts off), pick the
   phone, type the camera's name exactly as the Aosu app shows it (for example `Front Door`), and press **Show the
   door camera now**.

### What LittleBot does on the phone

1. Wakes it if it's asleep, and opens a lock screen that has no PIN.
2. Opens the Aosu app. From then on LittleBot's screen shows the phone's screen (only ever the Aosu app).
3. Taps the camera's name on Aosu's screen, so its live view opens. The camera is the one you asked for, else the
   one an alert named, else the one set on the dashboard; with none, the app stays as it opens. If Aosu is already in
   front (its doorbell "call" screen, or someone watching), it is shown as it is and nothing is tapped.
4. When it closes, the phone goes back to what it showed before (or its home screen), and back to sleep if LittleBot
   woke it. LittleBot never force-stops the Aosu app: a force-stopped app gets no notifications until it is opened
   again, and then the door alerts would stop.

Only fixed commands are sent to the phone. LittleBot taps only what the Aosu app itself shows (never a system
dialog or another app) and never types into the phone. A camera name you say or type is only compared with what the
phone's screen shows.

### When it opens by itself

| Setting (dashboard, Door camera) | Default |
|---|---|
| Show it by itself on a door alert | on |
| Opened by itself for | doorbell presses, a person, a package |

It only opens by itself when all of these hold:

* the alert was said out loud (so the quiet hours, sleep and the switches above count);
* nobody is talking to LittleBot (it says the alert; "show me the door" then opens it);
* nothing more important is on its screen: a video, a game, an activity, the browser, someone's phone mirroring, the
  baby camera (an info card is fine: the camera takes its place);
* nobody is using the phone (awake, unlocked, and an app other than Aosu or the home screen in front).

So an alert never wakes a sleeping LittleBot to show the camera. Asking for it does ("show me the front door", or
**Show the door camera now** on the dashboard).

Another alert while it shows keeps it open longer, on the same camera. It closes by itself after 45 seconds
(`door_camera.auto_seconds`); one you asked for after 5 minutes (`door_camera.max_minutes`): battery cameras run down
while someone watches. It also closes on STOP, sleep, a video or game starting, "stop mirroring", either parent's
switch going off, or the phone going away.

### If Aosu's screen doesn't match

LittleBot finds the camera's name on the app's start screen (with Android's own `uiautomator`) and taps the card
around it. If Aosu shows its cameras differently, give it taps instead, in `config/local.yaml`:

```yaml
door_camera:
  taps: [[0.5, 0.3]]       # where to tap, as parts of the phone's screen: the middle, a third of the way down
  app_start_seconds: 4     # a slow phone: give the app longer to open (3 to start with)
```

To find the spot: Developer options → **Pointer location** shows the x and y of a touch at the top of the phone's
screen; divide them by the screen's width and height. `door_camera.app_package` is the app's package name
(`com.glazero.android`, the Aosu app on Google Play).

### What isn't known yet

* **Whether Aosu lets its live view be mirrored.** Some apps make their video black when the screen is shared. The
  30-second check, before setting anything else up: say "mirror my Android phone" (phone mirroring), open a camera's
  live view in Aosu on the phone, and look at LittleBot. A picture means this works; black means it can't, with
  Aosu as it is.
* What Aosu's start screen looks like: whether it lists the cameras by name and a tap opens the live view (else use
  `taps`).
* Whether the live view keeps the phone's screen on. If the phone dims or locks during it, set its screen timeout
  longer.
* It takes a few seconds from the ring to the picture (finding the phone on the Wi-Fi, opening the app). No sound:
  the phone's sound stays on the phone (`mirror.sound`).

### Privacy

* It runs only when asked or on an alert, and nothing is recorded. The log says only that it opened or closed, and
  why.
* **Allow the door camera** is off until a parent switches it on; Phone mirroring's switch turns it off too, and
  `door_camera: {enabled: false}` in `config/local.yaml` switches it off whatever the dashboard says.
