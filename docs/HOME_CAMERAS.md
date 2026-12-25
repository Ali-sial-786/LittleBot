# Home cameras on LittleBot's screen

"Hey LittleBot, show me the garage camera" puts a home camera's live picture full screen on LittleBot's screen.
"Close the camera" (or "stop") brings the face back. It closes by itself after 10 minutes, and when a video, a game or
STOP comes. Asked for while LittleBot sleeps, it wakes LittleBot.

It works with cameras that stream on the home network by themselves (RTSP). The picture comes straight from the
camera to the robot: nothing goes through Eufy's (or anyone's) cloud.

> **Status.** Tested with a fake camera and ffplay in the code's tests (2026-12-07), and the garage camera's stream
> plays in VLC on a phone. Not yet tried on the robot.

## The garage camera (Eufy Outdoor Cam Pro, T8442)

### 1. Switch its stream on (once, in the Eufy Security app)

The camera, then **Settings** (the gear), then **Storage**, then **NAS (RTSP)**:

* switch it on;
* streaming: **Continuous** (otherwise it only streams while it sees motion);
* authentication: **Digest** (the password never crosses the Wi-Fi as it is);
* set a username and password for the stream (new ones, not your Eufy account's).

The app shows the address, like `rtsp://192.168.2.23/live0`. In the router, reserve that address for the camera
(DHCP reservation), so it doesn't change after a power cut.

Check it on a phone first: VLC, Open Network Stream, `rtsp://USERNAME:PASSWORD@192.168.2.23/live0`.

### 2. Add it to LittleBot (once, on the robot)

```bash
ssh -t alisial3@littlebot.local "cd ~/LittleBot && .venv/bin/python scripts/setup_camera.py"
```

It asks:

| Question | Answer |
|---|---|
| The camera's name | Enter (Garage) |
| Other names for it | Enter (outdoor, outside): "show me the outdoor camera" works too |
| The address | what the Eufy app shows: `rtsp://192.168.2.23/live0` |
| The stream's username | the one you set in the app |
| The stream's password | the one you set in the app (hidden while you type) |

It tries the stream, prints what it saw (`It works: h264 video, 2304x1296 ...`) and saves `data/cameras.json`,
readable only by you (chmod 600). LittleBot picks it up by itself: no restart.

`--list` shows the cameras (never a password); `--remove Garage` removes one. Run it again to change one.

## Using it

* **Voice:** "show me the garage camera", "show the outdoor camera", "what's happening outside?", "close the camera".
* **The screen:** hold the screen for 3 seconds, **Apps** tab, **Garage camera**, **Show**.
* **The dashboard:** Assistant page, **Home cameras**: Show, Close, "Allow the home cameras" (the parent's switch)
  and "Camera sound" (off by default).

## Settings (`homecams:` in config/local.yaml)

| Key | Default | Meaning |
|---|---|---|
| `enabled` | `true` | `false`: no home cameras, whatever the dashboard says |
| `sound` | `false` | the camera's sound through the system's sound (the dashboard's switch starts from this) |
| `max_minutes` | `10` | the view closes by itself after this long (0 = never) |
| `start_timeout_seconds` | `15` | no picture by then: it closes and says why |
| `extra_ffplay_args` | `[]` | more ffplay options |

## If it doesn't show

LittleBot says why, and the log has one line per open and close:

```bash
grep -a "homecams" ~/LittleBot/data/logs/littlebot.log | tail -20
```

| Said / logged | What to do |
|---|---|
| "I can't reach it on the network" (`the camera can't be reached`) | the camera is off or offline, or its address changed: check About Device in the Eufy app, then run setup_camera.py again |
| "it isn't sending its picture" | NAS (RTSP) was switched off in the Eufy app (a firmware update can do that), or the username or password changed |
| `cameras.json can be read by other users` | `chmod 600 ~/LittleBot/data/cameras.json` |
| `ffplay isn't installed` | `sudo apt install ffmpeg` |

## Privacy

* The stream's password is only in `data/cameras.json` (chmod 600) and on ffplay's command line while the picture
  shows (ffplay has no other way to take it). It never goes to the log, the dashboard, the voice or the bus.
* LittleBot doesn't record the camera and doesn't look at its picture: the voice can't see it either.

Code: `littlebot/homecams/service.py` (a subclass of the Nanit view, `littlebot/nanit/service.py`),
`littlebot/skills/homecams.py`, `littlebot/dashboard/routes/homecams_routes.py`, `scripts/setup_camera.py`.
