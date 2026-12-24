# LittleBot architecture

LittleBot is one Python process with a small number of threads, an in-process
event bus, a single explicit state machine and dependency-injected subsystems.
Everything runs the same way on a desktop (simulation), on the Raspberry Pi,
and in the offline demo; only configuration decides which device backends are
real and which are simulated.

```
                       ┌──────────────────────── main thread ────────────────────────┐
                       │  face/display.py  pygame loop @30 fps (idle 15–20 fps)       │
                       │  FaceController 546×320 → scaled to 1024×600 → window/HDMI   │
                       │  (cards and games: their own 1024×600 canvas, unscaled)      │
                       │  keyboard / touch / simulator panel                          │
                       └───────────────▲──────────────────────────────┬───────────────┘
                                       │ thread-safe FaceAPI commands  │ runtime.submit()
┌────────── camera thread ─────────┐   │                              ▼
│ vision/service.py                │   │   ┌──────────── asyncio runtime thread ─────────────┐
│ capture → downscale → detect     │───┼──▶│ dashboard (FastAPI/uvicorn)   activities engine  │
│ → tracker → events               │   │   │ AI voice (assistant)          media controller   │
└──────────────────────────────────┘   │   │ motion scheduler              behaviours (glue)  │
┌────────── audio threads ─────────┐   │   └──────────────────────────────────────────────────┘
│ audio/service.py output worker   │───┘                 ▲            │
│ wake word, "stop", push to talk  │◀────────────────────┘            │
└───────────────▲──────────────────┘          EventBus (pub/sub) ◀─────┘
                │ pipes: sound, words, levels
┌───────────────┴─── a process of its own ("the sound process") ──────┐
│ audio/duplex_process.py: microphone and speaker of a conversation,  │
│ or the microphone alone between conversations; LittleBot's own ears │
│ (audio/ears/): echo canceller, hearing network, word spotter        │
└─────────────────────────────────────────────────────────────────────┘
```

The sound process exists because sound can't wait: 10 ms of it have to be ready every 10 ms, whatever the face, the
camera or the dashboard are doing in the main process (docs/EARS.md, docs/PERFORMANCE.md).

## Core (littlebot/core)

| Module | Responsibility |
|---|---|
| `config.py` | Typed configuration (pydantic). Layering: defaults → `config/default.yaml` → `config/<mode>.yaml` → `config/local.yaml` → `--config` → `LITTLEBOT__SECTION__KEY` env. Secrets only from env/`.env` as `SecretStr`. Offline mode forces cloud off in code. |
| `events.py` | Thread-safe `EventBus` (sync callbacks, bounded queues, asyncio delivery, `wait_for`). `Topics` documents every topic and payload. |
| `state.py` | `StateManager` with the eight `RobotState`s and a validated transition table; publishes `state.changed` with the matching face state. |
| `arbiter.py` | `ResourceArbiter`: priority leases on face / speaker / microphone / screen / motors so behaviours never fight. Higher priority preempts (callback), lower is refused. |
| `runtime.py` | `AsyncRuntime`: the one asyncio loop, in a daemon thread (pygame owns the main thread). |
| `settings.py` | Parent-editable settings in SQLite with typed coercion and `settings.changed` events. Safety-critical `motion.physical_armed` is never persisted. |
| `storage.py` | Tiny thread-safe SQLite wrapper + JSON key/value store. |
| `interfaces.py` | Protocols for every subsystem + shared vocabularies (expressions, sounds, age groups, categories). |
| `context.py` | `RobotContext` – the dependency-injection container handed to every `create_service(ctx)` factory. |
| `clock.py` | Time source; `time_scale` makes scripted waits instant in tests. |
| `health.py` | What is wrong with LittleBot and what to do about it, in plain words: for the dashboard's Home page and for when somebody asks it. |
| `watchdog.py` | Tells systemd that LittleBot is alive, as long as its loops really turn; systemd restarts it when it hangs. |
| `backup.py` | A copy of the database and the small files every day; a damaged database is replaced by the last good copy at the start. |
| `night.py` | Night time: volume and brightness go down between two times of the day and come back in the morning; what they were is kept in the settings, so a restart in between loses nothing. |

## Subsystems

Each package exposes `create_service(ctx)` and implements a protocol from
`core/interfaces.py`. `app/robot.py` builds them in order (face → audio →
vision → motion → media → activities → ... → skills → live → assistant → wake; app/robot.py SUBSYSTEMS); later ones receive
earlier ones through `ctx`. A subsystem that fails to build or start is logged
and reported as degraded — the robot keeps running (only the face is mandatory).

| Package | Implements | Notes |
|---|---|---|
| `face/` | `FaceAPI` | Pure animation model (testable without a window) + pygame renderer + display loop/simulator panel. Thread-safe command queue. |
| `audio/` | `AudioAPI` | Output worker thread, procedural sound effects, TTS (mock/espeak-ng/piper/OpenAI) and STT (mock/vosk/OpenAI) providers, energy VAD, wake word and "stop" commands. **LittleBot's own ears** (`audio/ears/`, docs/EARS.md) take what the speaker plays out of the microphone, so people are heard while it talks, sings or shows a video; without them the microphone is shut while it makes a sound (half-duplex). |
| `chatgpt/` | — | Sign-in with a ChatGPT plan, live voice over WebRTC (`live.py`; `full_duplex.py`: talking over it, `voice_rtp.py`: lost packets filled in), hand-offs to the text model with LittleBot's tools, screen cards. |
| `vision/` | `VisionAPI` | Camera thread, Haar (or YuNet) face detection at reduced resolution and rate, smoothing + presence hysteresis, mirrored gaze mapping, experimental gestures. |
| `voices/` | — | `ctx.voices` (opt-in): whose voice that is, by two small speaker models (sherpa-onnx) whose voiceprints stay in the robot's database; how likely it is them, how likely nobody it knows (`likeness.py`). docs/VOICES.md. |
| `activities/` | `ActivityAPI` | YAML-scripted, age-tagged activities run by an async engine (prompts for caregivers, waits, branches, songs). |
| `media/` | `MediaAPI` | Parent allowlist of YouTube items, official IFrame Player API page driven through a token-protected bridge, kiosk/desktop browser backends, age gate and time limits. |
| `assistant/` | — | `ctx.assistant`: **the AI voice** (docs/ASSISTANT.md). Wake word → streaming speech-to-text (Deepgram) → one streamed Claude call that talks, uses LittleBot's tools, sets the face and puts cards up (`agent.py`) → a streaming voice (Cartesia). `one_to_one.py`, `partner.py`, `who_said.py`: only the one who said "Hey LittleBot" is heard, however many talk; `meeting.py`: somebody new is asked for their name (docs/VOICES.md). `care.py`: worrying words alert the parents and the model is told, personal details are scrubbed before the cloud, the child's real age and how to answer a child, `ai.min_age_months_for_cloud`, a daily request cap. GPT-Live (`chatgpt/live.py`, `ctx.live`) is its fallback. |
| `brain/` | — | Shared by the voices: the text model (Claude with ChatGPT behind it), the Claude provider, the prompts' pieces, identity, remembered notes, face tags. The old push-to-talk conversation engine was removed (2026-11-29). |
| `motion/` | `MotionAPI` | Servo joints with hard limits, eased interpolation, gestures, latched emergency stop, wheels; v5's RP2040 base drives the wheels and servos over one UART link, gated behind config + parent arming (simulated otherwise). |
| `power/` | — | `ctx.power`: the battery, read from an RP2040-Zero monitor's JSON lines on a USB serial port (stdlib termios, no pyserial; `firmware/battery_monitor/`). Percent, charging, temperature, time left; low / empty / hot alarms, the gentle low-battery line, the goodbye and clean power-off. Quiet and "not fitted" without a monitor. See docs/POWER.md section 8. |
| `mirror/` | — | `ctx.mirror`: a phone's screen on LittleBot's screen when a grown-up asks (voice tools in `skills/mirror.py`, the dashboard's Phone mirroring card). iPhone: UxPlay (AirPlay receiver "LittleBot", full screen, software H.264) runs only while asked for and stops after `mirror.wait_seconds` with no phone; its log lines say when mirroring starts and stops. Android: a phone paired once (`adb pair`) is found with adb (mDNS, `adb connect`) and shown with scrcpy, which exits when the phone goes. Takes `Resource.SCREEN` like the browser view (a game or video wins), never the speaker. See docs/MIRRORING.md. |
| `homecams/` | — | `ctx.homecams`: home cameras that stream on the home network (RTSP: the garage's Eufy Outdoor Cam Pro) on the screen when asked (voice tools in `skills/homecams.py`, the screen's Apps row, the dashboard's Home cameras card). The Nanit view's subclass: ffplay `-rtsp_transport tcp` full screen. The cameras and their stream passwords are in `data/cameras.json` (chmod 600, written by `scripts/setup_camera.py`); the password never reaches the log, the dashboard or the bus. See docs/HOME_CAMERAS.md. |
| `nanit/` | — | `ctx.nanit`: the Nanit baby camera's live picture on the screen when a grown-up asks (voice tools in `skills/nanit.py`, the dashboard's Baby camera card). An unofficial bridge (indiefan/home_assistant_nanit, pinned, built and signed in by `scripts/setup_nanit.sh`, run as the user unit `littlebot-nanit`, 200 MB cap) keeps the camera sending to its RTMP server on port 1935; ffplay plays `rtmp://127.0.0.1:1935/local/<uid>` full screen, retries until the picture comes (20 s), closes after `nanit.max_minutes`. LittleBot never reads the bridge's sign-in, only `data/nanit/cameras.json` (names, uids). Takes `Resource.SCREEN` at mirroring's priority, never the speaker. See docs/NANIT.md. |
| `calls/` | — | `ctx.calls`: WhatsApp video and voice calls through WhatsApp Web when a grown-up asks (instant phrases in `assistant/intents.py`, voice tools in `skills/calls.py`, the dashboard's WhatsApp calls card, a row in the on-screen settings). Chromium (the videos' launcher, app window, a saved profile in `data/whatsapp-profile` so the QR link survives, DevTools on localhost) runs only while WhatsApp is on the screen and its whole process group is killed afterwards (no background tab: the robot never rings by itself). The camera and microphone are granted to `https://web.whatsapp.com` only (`Browser.grantPermissions`); the window can't leave that site (`policy.py`). Every WhatsApp selector lives in `page_scripts.py`, with LittleBot's cover over the page (`calls.hide_chats`, on by default: only the QR code and a call show). Vision lends the camera for the time (`lend_camera` / `return_camera`; always recording pauses). Only people on the parent's list (`calls.contacts`) can be called; nothing of the chats is read, logged or sent anywhere. Not tried on the robot yet: [docs/CALLS.md](docs/CALLS.md). |
| `capture/` | — | `ctx.capture`: photos and videos when asked (voice tools in `skills/camera.py` and instant phrases in `assistant/intents.py`, the dashboard's Photos page). A photo is vision's own `capture_photo` after a 3-2-1 countdown card with a live viewfinder; a video is a vision frame sink (`add_frame_sink`) feeding one ffmpeg (rawvideo I420 from the camera frames + PipeWire/Pulse sound, H.264 veryfast + AAC, wall-clock timestamps so picture and sound line up) until "stop recording" or `capture.max_video_minutes`. Files stay in `data/gallery` (mode 600, never uploaded). The gallery card (`screens/cards/gallery.py`) shows them; videos play full screen with ffplay. Sharing: a 24-hour secret link `/share/<token>` on the dashboard's server (no login), sent as an ntfy notification (only the link passes through ntfy) and/or a QR code card (`capture/qr.py`, no library). See docs/PHOTOS.md. |
| `doorcam/` | — | `ctx.doorcam`: the Aosu door camera's live view on the screen (voice tools in `skills/doorcam.py`, the dashboard's Door camera card, and by itself on a `doorbell.event`). Aosu has no stream to read, so the paired Android phone with the Aosu app is worked through mirroring's adb (fixed commands only: wake, open a PIN-less lock screen, `monkey` the app, `uiautomator dump` + tap the camera's name, then HOME / back to sleep) and shown through mirroring's scrcpy (a session labelled "door camera"). Off until the parent's switch; closes after 45 s (alert) / 5 min (asked). See docs/DOORBELL.md. |
| `dashboard/` | — | FastAPI + vanilla JS parent dashboard; setup-code first run, scrypt passwords, server-side sessions, CSRF tokens, localhost-only by default. Away from home through Tailscale (`remote.py`, docs/REMOTE.md): it stays on 127.0.0.1 and `tailscale serve` passes on requests from the family's own Tailscale devices; LittleBot only reads Tailscale's state, answers its `.ts.net` name while serve points at its port and Funnel is off, and refuses any request marked as coming through Funnel. |
| `safety/` | — | `AgePolicy` (video/cloud gates, reply length), `PrivacyManager`, AI content validation. |
| `app/behaviours.py` | — | Reactive glue in one place: state → face, faces → gaze, person arrives → greeting / wake, idle → sleepy → sleep. |

## How a typical interaction flows

**Parent starts peekaboo from a phone**
1. `POST /api/activities/peekaboo/start` (session cookie + CSRF header) → `ctx.activities.start("peekaboo")`.
2. Engine acquires a lease on face + speaker (priority ACTIVITY), sets `PLAYING_ACTIVITY`.
3. Steps call `face.close_eyes()`, `audio.play_sound("whoosh")`, wait, `face.open_eyes()`,
   `face.set_expression("surprised")`, `audio.say("Peekaboo!")`...
4. `audio.say` publishes `audio.speech_started` / `audio.level` / `audio.speech_finished`; the face animates speech.
5. On completion the engine publishes `activity.finished`, releases the lease and returns the state to IDLE.

**Child appears in front of the camera**
camera thread → detector → tracker → `vision.person_present` + `vision.faces` →
`behaviours` → `face.track_gaze(x, y)` (soft gaze, explicit `look_at` still wins) and a happy greeting if idle (or wake from sleep).

**A voice conversation (Hey LittleBot, or SPACE on the robot)**
wake word → `assistant.voice_front(ctx).start_session()` → speech-to-text ends the turn → `care.py` checks (worrying words → parent alert; personal details scrubbed; age gate; daily cap) → `agent.Brain.respond()` streams sentences, each through `validate_reply()` → the voice says them while the face follows their mood → follow-up listening, then back to the wake word.

**Somebody talks over the voice** (the assistant's or GPT-Live's)
sound process: microphone − what is being played → "a person is talking" → the voice is turned down (0.1–0.2 s) → sure:
it stops and `interrupted` goes to `chatgpt/full_duplex.py`, what they said from their first word on goes to speech-to-text
(or ChatGPT) → words: the rest of the old answer is dropped; no words within 1.2 s (GPT-Live: 2.5 s): the voice carries on.

**"Hey LittleBot"**
the word spotter (sound process) is sure, or Vosk is, or each of them half → `audio/wakeword.py`: a song or story ends, a
video pauses → listening sound → `assistant.voice_front(ctx).start_session(...)` (the assistant, or GPT-Live). "Stop" alone
ends LittleBot's own song, story or timer without a conversation.

**Video**
`media.play(id)` → age gate + limits → lease (screen, speaker, face; priority MEDIA) → `PLAYING_MEDIA` →
face hidden → kiosk browser opens the local `/player?token=…` page which embeds the official IFrame player →
the page reports `ended` → controller stops, browser closes, `face.visible` → the eyes come back.

**First run**
the dashboard generates a one-time setup code, logs it and publishes `dashboard.setup`; the face
display shows it at the bottom of the screen until a parent claims the dashboard (physical presence
= permission). Parent password → scrypt hash in SQLite; sessions are server-side; mutations need a
CSRF token.

**Restart from the dashboard**
`robot.request_shutdown(restart=True)` → the process exits with code 75 → systemd
(`Restart=on-failure`) starts it again. A plain shutdown exits 0 and stays down.

**Phone mirroring**
"Mirror my iPhone" → `mirror_phone` (skills/mirror.py) answers with the steps and hands the start to
`skills/takeover.py` (after the answer, the chat carries on) → `mirror.start("iphone")` → `uxplay` waits →
the iPhone picks LittleBot → "starting mirroring" in its output → lease (screen; priority 45) → the phone fills
the screen → the phone stops (or "stop mirroring", STOP, a video or game) → uxplay exits → the face is back.

**Baby camera**
"Show the baby camera" → `show_baby_camera` (skills/nanit.py) answers and hands the start to `skills/takeover.py`
(the chat carries on) → `nanit.show()` → bridge unit active? (`systemctl --user is-active`) → lease (screen;
priority 45) → `ffplay rtmp://127.0.0.1:1935/local/<uid>` → "Input #0" = the picture → "close the camera" (or STOP,
a video or game, the stream ending, 30 minutes) → ffplay exits → the face is back. No picture in 20 s → it closes
and the voice says why.

**Door camera**
The doorbell rings → the Android phone's MacroDroid posts Aosu's notification to `/hooks/doorbell/<secret>` →
`skills/doorbell.py` says it and publishes `doorbell.event` → `doorcam` (allowed? nobody talking, screen free, phone
not in use) → `mirror.find_phone(door_camera.phone)` → adb: wake, unlock (no PIN), open Aosu → `mirror.begin(...,
label="door camera")` (scrcpy, lease priority 45) → tap the camera's name → 45 s (or "close the door camera", STOP,
a video or game) → mirroring stops → the phone back to what it showed, and to sleep if LittleBot woke it.

**STOP**
Dashboard STOP / keyboard X → `robot.stop_all()` → `system.stop_all` event, motion cancel, audio cut,
activity + media stopped, all leases revoked, state IDLE, neutral face.

## Concurrency rules

* Face API: non-blocking, thread-safe; render thread applies commands.
* Async subsystems never block the loop (blocking I/O in threads / `asyncio.to_thread`).
* Device threads communicate only via bus events and thread-safe APIs.
* Bounded queues everywhere; camera keeps only the latest frame.
* Vision pauses detection during video (CPU for Chromium) and drops to ~1.5 Hz while asleep.
* The face drops from 30 to 15–20 fps when nothing is animating.

## Modes

| | simulation | pi | offline |
|---|---|---|---|
| Window | 1024×600 (`display.scale`), simulator side panel | fullscreen 1024×600 (7" HDMI screen) | 1024×600 |
| Camera | webcam if present, else mock | USB UVC | mock |
| Mic / speaker | computer devices if present | USB devices | mock mic, speaker if present |
| TTS / STT | espeak-ng if installed / mock | espeak-ng (piper optional) / mock or vosk | local only |
| Cloud AI | parent opt-in | parent opt-in | forced off |
| Servos | mock | mock until calibrated + enabled + armed | mock |

## Testing strategy

`littlebot.testing` provides fakes for every protocol and `make_test_context()`
(in-memory DB, mock monitor, `time_scale=0`). Each subsystem has unit tests;
`tests/test_integration*.py` builds the real robot (headless, mock devices) and
drives it through the dashboard API. See PROJECT_STATUS.md for what is verified
with mocks vs. on real hardware.
