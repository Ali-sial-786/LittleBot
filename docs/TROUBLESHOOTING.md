# Troubleshooting (Raspberry Pi)

Start every investigation with:

```bash
cd ~/LittleBot
.venv/bin/python scripts/diagnose.py            # add --verbose for details, --json to share
```

Each FAIL/WARN line has a hint. The sections below explain the usual causes.
Hardware-specific advice is **UNVERIFIED** until the robot has been built.

## Where are the logs?

| What | Where / command |
|---|---|
| App log (rotating JSON lines, 3 x 2 MB) | `data/logs/littlebot.log` (`logging.file`, relative to `data/`) |
| Autostart user service | `journalctl --user-unit littlebot -b` (add `-f` to follow) |
| Headless system service | `journalctl -u littlebot -b` |
| "No journal files were found" | Raspberry Pi OS keeps user services' logs in the system journal: use `--user-unit littlebot` (as above), not `--user -u littlebot`; or grep the app log with `grep -a` (`grep -a "echo cancelling" data/logs/littlebot.log`; without `-a` grep may only say "binary file matches") |
| Launcher messages ("display ready ...") | same journal, tag `littlebot` |
| Kernel (USB, under-voltage, camera, touch) | `journalctl -k -b` or `dmesg` (may need `sudo`) |
| Previous boot (after a crash/reset) | `journalctl --user-unit littlebot -b -1`, `journalctl -k -b -1` |
| Pretty-print the JSON log | `tail -20 data/logs/littlebot.log \| python3 -m json.tool --json-lines` |
| Microphone "dead" with `audio.ears: off` and echo cancelling on, no errors | `nohup python3 scripts/watch_mic.py >> ~/mic_watch.log 2>&1 &`: a line each time the USB microphone heard someone but the echo-cancelled one LittleBot listens to stayed nearly silent |
| It hears the wake word but not your words since the motors were armed | The servos sit next to the microphone. `grep -a "quiet while listening" data/logs/littlebot.log \| tail`: a line per listening spell in which real servos were kept still (docs/MOVEMENT.md, "Quiet while listening"). `python3 scripts/watch_mic.py --all` for a minute with the motors not armed, then armed and nobody talking: a much larger "average" when armed is the servos (or their power) in the microphone |
| **What happened lately, readable** (gaps marked, warnings, the Pi's memory and temperature now) | `python3 scripts/log_timeline.py` (`--minutes 90`, `--since 21:40`, `--all`) |

More detail: set `logging.level: DEBUG` in `config/local.yaml` or start with `--debug`.

**Ask LittleBot.** With ChatGPT signed in and its tools on, ask "what went wrong?", "why didn't the camera
work?" or "check your debug log" (typed chat or voice). It reads the last 15 minutes of this log (up to
120; `littlebot/core/debug_log.py`, the same timeline as `scripts/log_timeline.py`, with plain-word notes
for common lines such as HTTP 429) and says what most likely happened. The log never holds what anyone
said, so it can tell you *that* a voice chat ended and why, not what was talked about.

**It stops responding for a while.** `littlebot/core/stall_watch.py` asks the main loop to answer
every second. When it doesn't within 2 s the log says `the main loop has been stuck for N s; it is
busy in: <file:line function ...>` (and `answered again after N s` when it recovers): that names the
code to fix. `LittleBot as a whole stood still` means the whole Pi froze (usually out of memory and
swapping, or a power dip). Memory low, swapping, heat and under-voltage are warned about as they
start, and a `health:` line every 5 minutes gives memory, swap, temperature, load and LittleBot's
own memory and CPU. `scripts/log_timeline.py` shows all of this in order.

**It stops answering in the middle of a voice chat** (and "Hey LittleBot" does nothing until the
chat's time limit). Every 20 s of a chat the log has a `live voice: still on` line: `mic 0 frames
sent` means the microphone stopped delivering sound. A microphone or speaker that gives nothing
for 2 s is now opened again (`the microphone stopped (nothing from it for 2 s); opening the
speaker and microphone again`); if that fails, or it stops a third time, the chat ends (`ending
(the microphone stopped)`) and the wake word listens again. It happening often points at the USB
side: `dmesg | grep -i usb | tail -30` shows resets (a weak power supply, or a hub). While the
voice chat has the speaker, the audio service no longer tests the speaker underneath it, and after
a video is closed for a chat the earcon waits until the browser has let go of the speaker.

## No picture on the screen

1. Cable in **HDMI0** (next to USB-C power)? Screen powered (backlight on)?
2. `cat /sys/class/drm/card*-HDMI-A-*/status` - `connected`? If `disconnected`, try
   another cable, or force the output with `video=HDMI-A-1:1024x600@60D` (DISPLAY_SETUP.md).
3. Works on a normal monitor but not on the 7" screen -> mode problem: DISPLAY_SETUP.md
   section 2 (1024x600 at 60 Hz). Is the screen's USB (power) cable plugged in?
4. You ran the vendor `LCD-show` script? Restore `config.txt`/`cmdline.txt` from the
   `.bak` files (or from your computer: the boot partition is FAT) - see DISPLAY_SETUP.md.
5. Boots to a console instead of the desktop: you flashed *Lite*, or the desktop failed -
   `sudo raspi-config` -> System Options -> Boot / Auto Login -> Desktop Autologin.

## It says its screen is busy, and shows no card

Something else is on the screen then, and LittleBot says what it is: a video, a game, an activity, the browser, a
camera, WhatsApp, Android, a mirrored phone. Close that ("close the browser", STOP), then ask again. The log has the
same words:

```bash
journalctl --user-unit littlebot --since "1 hour ago" | grep "no card shown"
```

`busy (something else is on it)` with nothing to be seen on the screen is a fault: send that log. Before the update of
December 2026 every card was refused like this while LittleBot was *asleep*; now it shows them
([SCREENS.md](SCREENS.md#while-littlebot-sleeps)).

## The screen is black, and LittleBot doesn't answer

1. Open the dashboard. If it says **LittleBot is in deep sleep**, press **Wake up**. Somebody pressed Deep sleep there, or
   LittleBot went into it by itself because its battery was empty although it is plugged in (the page says which).
   "Hey LittleBot" doesn't end a deep sleep, and neither does starting LittleBot again: it is still in it afterwards.
2. No dashboard at hand: switch the Raspberry Pi off and on (press its button twice quickly, wait until the green light has
   stopped flashing, then press it once). Over ssh: `rm ~/LittleBot/data/deep_sleep.json && systemctl --user restart littlebot`.
3. It is awake, but the speaker, the microphone, the camera and the touch are all gone: their USB sockets may still have no
   power (LittleBot was killed in the middle of waking up, say). `systemctl --user restart littlebot` switches them on
   again; so does switching the Raspberry Pi off and on.

## Wrong resolution / blurry / squashed face

- The panel is 1024x600; anything else is scaled by the screen's own chip and looks soft.
  `diagnose.py --section display` shows the EDID modes and the active one. LittleBot asks for
  1024x600 at start-up (`display.output_mode`); `video=HDMI-A-1:1024x600@60` sets it from boot.
- Bars at the sides / a squashed face after moving from the 3.5" screen: `config/local.yaml` still has
  the old `display: width: 480, height: 320, output_mode: "720x480@60"` (the log warns); remove those
  lines (DISPLAY_SETUP.md section 7).
- `hdmi_cvt` / `hdmi_mode` / `display_rotate` in `config.txt` are ignored on the Pi 5.
- Face drawn in a small window or with the desktop panel visible: `display.fullscreen: true`
  in `config/local.yaml`; check `diagnose.py --section config`.

## No sound / sound from the wrong device

The Pi 5 has **no headphone jack**; sound must go to the USB speaker. HDMI audio goes to
the screen, which (most likely) has no speaker.

1. `aplay -l` - is the USB speaker listed (`USB-Audio`)? If not: re-plug, try another
   port, check `journalctl -k -b | grep -i usb` for errors or over-current.
2. Desktop volume icon (right-click) -> choose the USB device as output. Or:
   `pactl list short sinks` then `pactl set-default-sink <name>`.
   On Trixie/Bookworm the sound server is PipeWire; `wpctl status` shows the same.
   Sound keeps going to the screen: see the next section.
3. Pin it for LittleBot: `audio.speaker.device: "<name substring>"` in `config/local.yaml`
   (names from `scripts/check_audio.py --list` or `diagnose.py --section audio --verbose`).
4. Test outside the app: `speaker-test -t wav -c 2 -l 1` or
   `aplay /usr/share/sounds/alsa/Front_Center.wav` (start with low volume!).
5. Very quiet: check `alsamixer` (F6 -> the USB card) and the app volume/ceiling
   (`audio.speaker.volume`, `max_volume`, dashboard volume).
6. Crackling / dropouts at high volume: often power - see POWER.md (600 mA USB limit).
7. Crackling or short gaps at any volume: the journal says which it is.

   ```bash
   journalctl --user-unit littlebot --since "1 hour ago" | grep -E "gap\(s\)|dropout"
   ```

   * `audio: 3 gap(s) in 41.2 s of sound ...: this computer was too busy to keep up` (songs, stories, typed answers):
     something keeps the robot very busy for longer than 0.3 s. `top` shows what; see
     [High CPU or temperature](#high-cpu-or-temperature).
   * `live audio: sound of this call: 2 gap(s) in the voice (90 ms), 0 speaker and 0 microphone dropout(s)`: gaps come
     from the internet connection (Wi-Fi), dropouts from the robot itself or its USB devices.
   * Neither, and it still crackles: the cable, the USB port or the speaker. Try another port, not a hub.
8. **It talks (the face moves) but nothing is heard, with echo cancelling on**: the echo canceller may be playing
   on another output, e.g. the ReSpeaker Lite microphone's own headphone socket (it happened on the robot after
   the USB plugs were swapped: WirePlumber links it elsewhere when the speaker isn't there yet as PipeWire
   starts). See where it plays: `pw-link -l | grep -A3 littlebot_ec_playback`, or
   `.venv/bin/python -m littlebot.audio.ec_route`; move it to the speaker with `... ec_route --fix`.
   LittleBot checks this itself when it starts and at every conversation, and moves it back (log:
   `audio: the echo canceller plays on ..., not on the speaker ...: moved it back to the speaker`);
   `scripts/setup_echo_cancel.sh --check` reports it as a FAIL.

## Sound comes out of the screen (HDMI) instead of the speaker

YouTube in Chromium, `aplay` / `speaker-test` without `-D`, and LittleBot without
`audio.speaker.device` all play on the system default output. If that is HDMI:

- **One-off fix**: `wpctl status`, find the USB speaker (`UACDemoV1.0`) under
  *Audio -> Sinks*, then `wpctl set-default <ID>` with the number in front of it
  (the `*` marks the default). WirePlumber remembers this across reboots, until someone
  picks HDMI in the volume menu.
- **Permanent fix** (the installer runs it; no sudo, run it as the desktop user):

  ```bash
  scripts/set_default_speaker.sh --dry-run   # what it would do
  scripts/set_default_speaker.sh             # USB speaker + USB microphone become the defaults
  ```

  It adds a WirePlumber rule that ranks USB above HDMI
  (`~/.config/wireplumber/wireplumber.conf.d/51-littlebot-usb-audio.conf`; on Bookworm
  `~/.config/wireplumber/main.lua.d/51-littlebot-usb-audio.lua`), restarts WirePlumber
  and runs `wpctl set-default` for the USB devices. With the speaker unplugged, HDMI is
  the fallback; plug it back in and USB wins again. Wrong device (e.g. the speaker's
  own microphone)? `--speaker NAME` / `--mic NAME` (part of the name). Undo: `--undo`.
- Check: `wpctl inspect @DEFAULT_AUDIO_SINK@ | grep node.description`.
- Only one app still uses HDMI: it was moved there by hand. Move it back in the volume
  menu, or restart the app.

## Microphone not found / not hearing

1. `arecord -l` lists the USB microphone? Record 3 s and play it back:
   `arecord -d 3 -f S16_LE -r 16000 /tmp/t.wav && aplay /tmp/t.wav` (delete it afterwards).
2. `alsamixer` -> F6 -> USB mic -> F4 (capture): is capture muted or very low?
3. Set `audio.microphone.device` to its name substring.
4. The parent dashboard can switch the microphone off (privacy) - check it is enabled.
5. `sounddevice unavailable: PortAudio library not found` -> `sudo apt install libportaudio2`.

## LittleBot doesn't hear me (while it talks, sings or shows a video)

1. **Home** on the dashboard: "LittleBot needs your help" says when the microphone or the speaker is missing or its own
   ears couldn't start.
2. Run the **hearing test**: **Audio & devices** → **Does it hear you while it talks?** (or, with LittleBot stopped,
   `.venv/bin/python scripts/check_hearing.py`). It takes a minute and says what would help.
3. [EARS.md](EARS.md#if-it-doesnt-hear-you): where to put the microphone, the volume, the settings, the journal's lines.

## Several people in the room

LittleBot listens to whoever said "Hey LittleBot" ([ASSISTANT.md](ASSISTANT.md#one-person-at-a-time)).

- **It doesn't answer me** (any more): say "Hey LittleBot" yourself. That always works, also in the middle of somebody else's
  conversation, and from then on it is yours.
- **It answers what others say:** switch on **Recognise family voices** (dashboard, Privacy). Who's who says whether the voice
  models are there; without them LittleBot goes by the sound of "Hey LittleBot" alone. It gets better still with the
  family's voices recorded.
- **It never asks a visitor for their name:** the same switch, and **Ask new people for their name** (Who's who).
- **Everybody is to be heard** (a quiz with the whole family): Who's who → **Who LittleBot listens to in a conversation** →
  **Everybody who talks**.

What it decided, in numbers: `grep -a "the one it talked with" data/logs/littlebot.log | tail`. More:
[VOICES.md](VOICES.md#6-troubleshooting).

## "Hey LittleBot" and "stop" during a song or a video

"Hey LittleBot" and "stop" work in the quiet but not during a song or a video: LittleBot's sound has to go through PipeWire
for that ([PI_SETUP.md](PI_SETUP.md#echo-cancelling)). `.venv/bin/python scripts/diagnose.py --section audio` says whether it
does (`ears_between`), and `scripts/setup_echo_cancel.sh --check` what to install or run (each FAIL line).

- The journal says "audio: echo cancelling off (not set up on this robot ...)": run
  `scripts/setup_echo_cancel.sh`. "... exist, but another device was chosen": `audio.speaker.device`
  or `audio.microphone.device` names a USB device in `config/local.yaml`; remove it (or set `auto`).
- `wpctl status` has no "LittleBot ... (echo cancelled)" devices: `journalctl --user -u pipewire -b | grep -i echo`
  (a missing `libspa-0.2-modules` / `libpipewire-0.3-modules`, or the USB devices weren't found:
  `--mic NAME` / `--speaker NAME`).
- They are in `wpctl status` but not in `arecord -L` / `scripts/check_audio.py --list`: the ALSA
  plugin is missing (`sudo apt install pipewire-alsa`) or `~/.config/alsa/asoundrc` lost LittleBot's block (run the
  script again).
- No sound, or the voice sounds odd, through it: `scripts/setup_echo_cancel.sh --remove` puts
  everything back as before (USB devices as the defaults).
- To compare with how it was before LittleBot had its own ears: `scripts/set_config.py audio.ears off`, restart; back
  with `audio.ears auto`.

## Camera busy or not found

1. `v4l2-ctl --list-devices` - the USB camera appears with (usually) two `/dev/videoN`
   nodes; the first is the image stream. On the Pi 5, `/dev/video19` and up are the ISP /
   decoder (`pispbe`, `rpi-hevc-dec`) - **not** cameras.
2. "Device busy": another program has it. `diagnose.py --section camera` shows which
   process; often a second LittleBot (user service + manual start, or user + system service).
   `fuser -v /dev/video0` also tells you.
3. Permission denied: `groups` must include `video` (installer adds it; log out/in).
4. Blank or very slow frames: use MJPG at 640x480 (`camera.fourcc: MJPG`, the default);
   use a blue USB 3 port; check power (USB limit).
5. The dashboard's camera privacy switch may be off.
6. Face detection never triggers: `diagnose.py --section camera` reports which detector
   (Haar / YuNet) is usable; with the OpenCV 5 pip wheel Haar is unavailable and YuNet
   needs its model file (`scripts/download_models.py`, if present).

## Dashboard unreachable from the phone

1. Is it running? `curl -sI http://127.0.0.1:8765/ | head -1` on the Pi.
2. Phone access is **off by default**. `diagnose.py --section network` says
   "phone access disabled" until you set `dashboard.lan_access: true` (and restart).
3. Same network? The phone must be on the same Wi-Fi - not mobile data, not a guest
   network (guest networks usually block device-to-device traffic).
4. Use the IP shown by diagnose (`http://192.168.x.y:8765`). `littlebot.local` needs mDNS:
   works on iPhone/macOS, on Android only in some browsers - use the IP there.
5. Firewall: Raspberry Pi OS has none by default; if you added `ufw`, allow 8765 from your LAN only.
6. Login problems: the first-run setup code is in the log (`grep -i setup data/logs/littlebot.log`).

## High CPU or temperature

1. `vcgencmd measure_temp` - above ~80 C the Pi 5 throttles. Is the active cooler's fan
   spinning under load (`diagnose.py --section power` shows RPM)? Is the fan cable in the
   FAN connector? Does the screen or enclosure block the airflow?
2. `perf_monitor.py` (PERFORMANCE.md) shows whether LittleBot or Chromium is the load.
3. Reduce load in `config/local.yaml`: `display.fps: 24`, `display.idle_fps: 10`,
   `camera.detect_fps: 3`, `camera.capture_fps: 10`.
4. YouTube in Chromium is the heaviest part (software video decoding, up to 480p-720p in the
   1024x600 player); keep video sessions short (that is also the parental default).

## The battery goes down although it is plugged in

The charger is too weak for a LittleBot that is awake; the battery card on the dashboard's Home page then says **Charger too
weak**. Use a USB-C charger with Power Delivery (45 W or more) and a cable with USB-C at both ends, in the battery
board's own socket (not the Raspberry Pi's). Until you have one, let it charge in **deep sleep**. More:
[POWER.md](POWER.md#87-plugged-in-but-the-battery-goes-down).

## Under-voltage / "power supply is not capable of supplying 5A"

- `vcgencmd get_throttled` not `0x0`, a lightning-bolt icon, or the 5 A warning popup:
  read [POWER.md](POWER.md). Use the official 27 W PSU for bring-up; test power banks
  with the procedure there. Symptoms of bad power: USB devices disappearing, random
  reboots, SD card errors, sound crackles.

## Service won't start (autostart)

1. `systemctl --user status littlebot` and `journalctl --user-unit littlebot -b | tail -50`.
2. "no desktop session after 90s": Desktop Autologin is not enabled, or you only logged
   in over SSH. Enable it in raspi-config, or start it from the desktop session.
3. "start request repeated too quickly": it failed 5 times in 10 minutes. Fix the cause,
   then `systemctl --user reset-failed littlebot && systemctl --user start littlebot`.
4. `.venv/bin/python not found`: re-run `scripts/install_pi.sh`.
5. Works when started by hand but not as a service: compare environments - the service
   reads `~/.config/littlebot/littlebot.env`; try `SDL_VIDEODRIVER=x11` there.
6. Window opens on the wrong screen or not at all under Wayland: set
   `SDL_VIDEODRIVER=x11` (uses Xwayland) or `SDL_VIDEODRIVER=wayland` in that file.
7. Two copies running: `systemctl is-enabled littlebot` (system) and
   `systemctl --user is-enabled littlebot` - keep only one enabled.

## Out of memory / Chromium killed

- `diagnose.py --section memory` shows available RAM, swap (zram on Trixie via
  `rpi-swap`, a swap file via `dphys-swapfile` on Bookworm) and OOM kills this boot.
- Close the Pi's own browser tabs; don't run the desktop browser and the kiosk at once.
- See PERFORMANCE.md for the memory budget.

## SD card full or read-only

- `df -h /` - free space with `sudo apt clean`, `journalctl --vacuum-size=100M`, deleting
  old `data/perf/*.csv`.
- A file system that suddenly turns read-only usually means a failing card or a power
  problem: back up `data/` and `config/` immediately (PI_SETUP.md, Backups).

## ChatGPT sign-in or live voice

See the troubleshooting table in [CHATGPT.md](CHATGPT.md#5-troubleshooting): code sign-in off,
expired sign-in, "not available for this account or region" (403), plan usage limit (429),
endpoint changed (404), "Not installed on this robot yet", echo, talking over it, volume.

## Anything else

Collect and share: `diagnose.py --json`, the last 100 lines of
`journalctl --user-unit littlebot -b`, `journalctl -k -b | tail -100`, and what you did just
before the problem.
