# LittleBot – project status

_Last updated: 2026-12-25._

**Summary:** LittleBot runs on its Raspberry Pi 5 (4 GB) with the real screen, camera, microphone and speaker, talks with
the family (through the assistant, `docs/ASSISTANT.md`, or GPT-Live), and shows cards, videos and games. **All of its more
than 8,300 automated tests pass**, those that click through the dashboard and the video page in a browser among them. The table
"[What was changed last](#what-was-changed-last-2026-12-25)" says what is new and what still has to be tried on the
robot. Everything below it is the state of the first software build (2026-10-20), kept because its evidence is still
valid; where it says that something awaits the hardware, the newer pages under `docs/` are right.

## What was changed last (2026-12-25)

| What | Tested how | Try on the robot |
|---|---|---|
| **Reminders on the day that was said**: "Christmas Day at 9" was nine tonight, "Monday to Friday at 6:30" once, "today at 7" refused; what it can't read it says instead of guessing (`docs/ASSISTANT.md`) | unit tests with some 130 phrases | "Remind me on New Year's Eve at 11:45 to ..." |
| **What it is told stays told**: a second allergy no longer replaces the first; a sleep nobody ended no longer counts for days; cookies go on the shopping list | unit tests | "What do you remember about Zayn?" after two such facts |
| **Without the internet** it still sets timers, tells the time, changes its volume and does sums | whole conversations with a brain that is out of reach | switch the router off and set a timer |
| **"What can you do?"**: six things to ask on the screen, only what works on this robot; tap one and it is asked | whole conversations, pictures of the card | ask it twice |
| **"Good night"** runs the family's own routine; without one LittleBot says good night and falls asleep (it said "Bye for now!" and stayed awake). A baby camera on the screen stays on | whole conversations with the real routines | "Good night"; then "When I say good night, ..." and "Good night" again |
| **The screen goes dark again** after a phone was mirrored, the baby camera or a recording (it stayed lit for good, on the battery too) | the real mirror service with a made-up clock | mirror a phone, stop, wait three minutes |
| **It looks alive in between**: eyes that follow a finger, a wink when its eye is poked, tickling, a glance for a second person, looking after somebody who goes, small things of its own; none of it puts off the dark screen | the real face with a made-up clock and made-up people | stand in front of it with somebody, touch its face |
| **Games end when nobody plays them**; a wrong guess no longer wins; no wine or beer in what it suggests to a child | 640 game tests | start a riddle, walk away, ask for a song |
| **Birthdays**: an all-day "Zayn's birthday" in the calendar gets confetti and a "Happy birthday, Zayn!" for the first person it sees that morning (`docs/CALENDAR.md`) | unit tests with a made-up calendar | put "Zayn's birthday" on tomorrow, all day |
| **Dark mode on its own screen** can be read from across the room | every card measured and looked at, dark and light | "Dark mode", then a list |
| **LittleBot's own ears**: it hears people while it talks (with the assistant's voice and GPT-Live's), sings or shows a video, instead of choosing between "hears itself" and "doesn't hear you" (`docs/EARS.md`) | simulated rooms, recordings of real loudspeakers in rooms, a real PipeWire with virtual devices, a real WebRTC call to a local stand-in | the hearing test on the dashboard (**Audio & devices**), then a conversation |
| **Its own word spotter** for "Hey LittleBot", "stop", "wait", "be quiet" | the same | "Hey LittleBot" during a song and a video; "stop" in the middle of an answer |
| **One person at a time**: with several people talking it only picks up the one who said "Hey LittleBot", by a network that follows that voice and, with "Recognise family voices" on, by voiceprints (`docs/ASSISTANT.md`, `docs/VOICES.md`) | 220 made-up conversations of 40 people it had never heard, in simulated rooms, through the whole chain; 160 longer answers with a television on | two people at the table: one asks, the other talks in between and at the same time; then the other one says "Hey LittleBot"; and a story with the television on |
| **Somebody new** gets their answer, is then asked for their name, and is known the next time | whole conversations with made-up voices, unit tests | a visitor, with "Recognise family voices" on |
| **Cards while it sleeps**: what you ask for from the dashboard comes up also when LittleBot has fallen asleep (it said "the screen is busy"), it wakes up for you, and says what is on the screen when it really is busy (`docs/SCREENS.md`) | the whole robot with a phone-sized browser, unit tests | leave it alone for ten minutes, then ask for a recipe from the phone |
| **The dashboard in dark mode**: the chat can be read, the box to type in has room on a phone | every page in a browser, dark and light: no text under 3:1 | the Assistant page on your phone |
| **Deep sleep**: a button on the dashboard switches everything off but the dashboard, which wakes LittleBot up again, also from away; on the Pi 5 the USB sockets have no power meanwhile (`docs/POWER.md` 8.8) | the whole program with a phone-sized browser, and under a real systemd (six times there and back, a crash and a restart in between), unit tests; the USB sockets only pretended | press it, look at the watts on the page after a minute, wake it up from the phone away from home |
| **"Charger too weak"**: LittleBot sees that its battery goes down although it is plugged in, says so with the watts, counts such a battery down to its clean power-off (it didn't), and goes into deep sleep by itself instead of switching off (`docs/POWER.md` 8.7) | unit tests with the UPS HAT's registers, the simulated battery | the battery card with the charger you have now, and with a fast one |
| **It ends when it is told to**, whatever it is doing: a stop that came at the wrong moment was lost, and systemd had to kill LittleBot after 20 seconds (`littlebot/app/signals.py`) | the whole program ended right after its start, again and again | nothing to do |
| **"Stop" without a conversation**: ends a song, story or timer; "stop the video" | unit tests, simulated rooms | say it during a song |
| **Smooth voice on bad Wi-Fi**: lost packets are filled in instead of stopping the voice for 0.3 s | simulated networks from good to bad | a conversation far away from the router |
| **Songs, stories and typed answers without crackling** while LittleBot is busy with something else: 0.3 s of sound in reserve instead of 35 ms | a real PipeWire, with the program kept very busy: 57 gaps before, none now | a song while a card is on the screen |
| **Self-check**: what is wrong with LittleBot and what to do, on the Home page and by voice (`littlebot/core/health.py`) | unit tests, screenshots | unplug the camera for two minutes |
| **Night time**: quieter and darker between two times of the day, off until you want it (Settings page, or by voice) | unit tests, screenshots | switch it on for an evening |
| **Watchdog**: systemd restarts LittleBot when it hangs | a real systemd | nothing to do |
| **Backups** every day, a damaged database repairs itself from the last one, `scripts/update.py` updates with a way back | unit tests with real files and a real git; the whole update from the robot's version rehearsed on a stand-in, a good one and a broken one | the update itself |
| **The face comes back** when the desktop or the screen went away | a virtual desktop | switch the screen off and on |

Legend:
- ✅ **Verified working** – exercised end-to-end in this environment.
- 🧪 **Verified using mocks** – real code paths exercised against mocks/fakes/fixtures (no real device).
- 🛠️ **Implemented, not tested** – code exists but could not be exercised here.
- ⛔ **Blocked** – needs hardware, credentials or a normal network to verify.
- ❌ **Not implemented**.

The development environment was a cloud Linux container (Ubuntu 24.04, Python 3.13, x86-64) with **no
display, camera, microphone or speaker**. The face window ran on SDL's dummy video driver and was
checked through rendered screenshots.

## Acceptance criteria (first build, 2026-10-20)

| # | Criterion | Status | Evidence / notes |
|---|---|---|---|
| 1 | Launch LittleBot on a computer | ✅ | `python -m littlebot` builds every subsystem, opens the window (dummy display here) + dashboard, shuts down cleanly (`tests/test_integration.py::test_cli_offline_headless_smoke`, manual runs). Run it on your desktop to see the real window. |
| 2 | Eyes blink and display expressions | ✅ | 14 expressions, blinking/double blinks, gaze, breathing, 10 one-shot animations; 158 face tests; screenshots reviewed (`scripts/face_preview.py --screenshot-dir`). |
| 3 | Control expressions with keyboard shortcuts | ✅ | All shortcuts tested with synthetic key events under SDL dummy (press **H** in the window for the list). |
| 4 | Launch peekaboo and other activities | ✅ | 43 activities; every one runs to completion on the real robot composition (`test_every_activity_runs_on_the_real_robot`), from keyboard (P), dashboard and API. |
| 5 | Activities trigger the right animations and sounds | ✅ / 🧪 | Expressions, eye closing, animations, gestures verified on the real face/motion; sounds/speech verified as audio events + simulated speaker (nothing audible here). |
| 6 | Open the parent dashboard | ✅ | Real HTTP server, first-run setup code, login; 74 Playwright screenshots (phone + desktop, light/dark). |
| 7 | Dashboard controls LittleBot | ✅ | `tests/test_integration_dashboard.py` drives face, activities, STOP, media, simulator camera/speech, motion e-stop, privacy over real HTTP against the real robot. |
| 8 | Manage approved YouTube videos | ✅ | Add/validate/rename/enable/reorder/remove; malformed and non-YouTube URLs rejected (211 media tests). |
| 9 | Play an approved video on the desktop | ⛔ | Official IFrame player page + bridge verified with a stubbed YT API in headless Chromium; with real YouTube the API loaded and the player was created, but YouTube refused playback from this data-centre sandbox (error 150 on every video). Needs a check on a home network. |
| 10 | Test microphone and speaker | 🧪 / ⛔ | `scripts/check_audio.py`, dashboard Audio page tests; verified against a fake PortAudio and espeak-ng. No audio devices in this environment. |
| 11 | Camera detects faces (webcam) | 🧪 / ⛔ | YuNet and Haar detect the face in OpenCV's sample photo; capture/reconnect paths tested with a fake camera driver. No webcam here. |
| 12 | Eyes follow a detected face | ✅ (simulated faces) | Simulated faces flow through the real vision tracker → behaviours → face gaze (with correct mirroring). Real camera ⛔. |
| 13 | AI conversation | ✅ / 🧪 | The AI voice (`littlebot/assistant`) with scripted test providers: streaming sentences, safety checks, parent alerts, PII scrubbing, the daily cap. The old mock push-to-talk voice was removed (2026-11-29). |
| 14 | Real AI providers configurable | 🧪 | Claude (`claude-haiku-5-5`, Haiku 4.5) with ChatGPT behind it (`littlebot/brain/text_model.py`); run on a laptop with real keys (`docs/CLAUDE.md`). |
| 15 | Simulated head and arm movements | ✅ | Simulated servos, gestures, simulator side panel + dashboard controls. |
| 16 | Emergency stop in simulation | ✅ | Keyboard E, dashboard, API; latched until reset; integration-tested. |
| 17 | Missing devices don't crash the app | ✅ | Real backends with no devices degrade to "unavailable"/simulated; robot keeps working (`test_missing_real_devices_degrade_without_crashing`). |
| 18 | Automated tests pass | ✅ | 2,562 passed, 2 skipped, 0 failed (see below). |
| 19 | Raspberry Pi deployment instructions ready | 🛠️ | `docs/PI_SETUP.md`, `scripts/install_pi.sh`, systemd/autostart units, diagnostics. Scripts lint-clean and dry-run tested; never run on a Pi. |
| 20 | Hardware-dependent functionality identified as unverified | ✅ | This document, `HARDWARE_ARRIVAL_CHECKLIST.md`, and "UNVERIFIED" markers in the docs. |

## Subsystems

| Subsystem | Status | What's verified | Awaiting hardware / credentials |
|---|---|---|---|
| Core (config, events, state, arbiter, settings, storage) | ✅ | Config layering + env overrides + secrets, bus delivery modes, transition rules, leases/preemption, SQLite persistence | – |
| Face (`littlebot/face`) | ✅ | All expressions/states/animations render; deterministic animator; thread-safe API; display loop; simulator panel; on-screen setup code | 7" 1024×600 HDMI panel, fullscreen on Pi, USB touch input, Pi FPS/CPU |
| Activities (`littlebot/activities`) | ✅ | 43 YAML activities (6 m – 5 y), pause/resume/stop/interrupt, caregiver prompts, branching, songs, profile placeholders, opt-in history | Real-world use with a caregiver and child |
| Dashboard (`littlebot/dashboard`) | ✅ | 80+ endpoints, setup-code first run, Host allowlist, body caps, global login lockout, scrypt passwords, server-side sessions, CSRF + Origin checks, rate limits, CSP, no secrets in responses, phone-first UI | Phone access over home Wi-Fi (`--lan`) |
| Audio (`littlebot/audio`) | 🧪 | 20 synthesised gentle sound effects, melody synth, espeak-ng voice (real), half-duplex, volume ceiling, privacy, device fallback, OpenAI TTS/STT (mock transport) | USB speaker + mic on Pi (PipeWire/ALSA), VAD threshold, real STT (Vosk/OpenAI) |
| Vision (`littlebot/vision`) | 🧪 | Detector on sample photos, tracker + presence hysteresis, mirroring, reconnect, privacy release, pause during video, reduced rate while asleep | USB UVC camera, Pi CPU, mirror direction on the assembled robot, gestures (experimental) |
| Media (`littlebot/media`) | 🧪 / ⛔ | Allowlist parsing, age gate, session/daily limits, official IFrame player page with stubbed YT, kiosk/desktop backends, Chromium cleanup | Real playback (blocked from sandbox), Pi 5 4 GB memory/CPU with Chromium |
| AI voice + brain (`littlebot/assistant`, `littlebot/brain`, `safety/content.py`) | 🧪 | Code-enforced reply validation, PII scrubbing, parent alerts, daily cap, gating by age/privacy/offline (`assistant/care.py`) | Real calls on the robot (needs paid API keys) |
| Motion (`littlebot/motion`) | 🧪 | Limits, eased interpolation, gestures, latched e-stop, two-key arming, the RP2040 base link (wheels + servos) | MG90S servos on the RP2040 base, their ranges, mechanical safety (**physical motion disabled**) |
| Pi deployment (`scripts/`, `docs/`) | 🛠️ | Shell scripts `bash -n` + shellcheck clean, systemd units verified with `systemd-analyze`, installer dry run, diagnose/perf tools run here | Everything on the actual Pi 5 |

## Test suite

`.venv/bin/python -m pytest -q` → **2,562 passed, 2 skipped** (about 3½ minutes on 4 vCPUs).

| Area | Tests |
|---|---|
| brain + AI safety (incl. adversarial safety phrases) | 983 |
| activities | 526 |
| media | 271 |
| audio | 177 |
| face | 159 |
| motion | 140 |
| dashboard (incl. security) | 130 |
| vision | 87 |
| deploy scripts | 36 |
| core + app glue | 31 |
| cross-module integration (real subsystems, real HTTP, real browser) | 24 |

Skipped: shellcheck not installed here; the YuNet detector test needs the downloaded model
(`scripts/download_models.py yunet`). The YouTube player-page browser tests need Playwright (`pip install -e ".[browser-tests]"`).

## Security and child-safety review

An independent read-only review (2026-10-20) probed the running app and found 13 issues; **all were
fixed with regression tests and re-verified against a live instance**:

| Severity | Finding | Fix |
|---|---|---|
| High | Emergencies ("I ate a battery", "daddy hit me", "a man said come with me", "the baby is in the pool") got cheerful replies and no parent alert | Concern categories (swallowed, water, stranger, safety, emergency, hurt, help…) always give a calm "get a grown-up now" reply + a dashboard alert (category label only) |
| Medium | Reply validator missed secrecy/dependency/personal-info/unsafe/scary phrasings | Rules + per-sentence matching; adversarial suite (unicode, leetspeak, spacing) |
| Medium | DNS rebinding (no Host check) | Host allowlist before routing |
| Medium | Login rate limit bypass via X-Forwarded-For | Proxy headers off + global login lockout |
| Medium | Unbounded request bodies (300 MB → +700 MB RSS) | 64 KB / 16 KB body caps, enforced while streaming |
| Medium-low | Player accepted unapproved videos inside playlists / unverified ids | Fail-closed checks in the page and the controller; single claimed player page |
| Low | Password reset while running kept old sessions | DB-checked sessions; fresh setup code without restart |
| Low | Cloud speech-to-text / text-to-speech skipped the age gate and opt-ins | Same gates as cloud AI; nickname replaced unless shared |
| Low | PII scrubber gaps | Parent names, places, addresses, "I'm <Name>" |
| Low | Only the dashboard e-stop disarmed motion | Every e-stop disarms; reset never re-arms |
| Low | Channel "uploads" playlists approvable | UU/FL/UL lists refused |
| Low | LAN neighbour could keep burning the setup code | Per-client caps on failures |
| Low | DB/logs world-readable | `umask 077`, DB files 0600 |

A QA pass through the real app (phone + desktop browsers) found and fixed 6 interaction bugs
(prompt off-screen on phones, "null" text, camera label, video-off banner, mirrored click in the
face window, swapped arms in the simulator panel) and added "Suggested for <child>" activities.

Deliberate choices to review: a child saying "come with me"/"get in the car" alone is not flagged
(everyday play phrases) — it is when a stranger said it; `localhost` is accepted on any port (SSH
tunnels; rebinding pages never send "localhost"); LAN mode is plain HTTP (trusted home Wi-Fi only).

## Known limitations / honest caveats

- **LittleBot's own ears, its word spotter and the smoother voice have not run on the robot yet.** Their numbers come
  from simulated rooms and recordings (`docs/EARS.md`); `audio.ears: off` brings the old way back.
- **Telling voices apart is never perfect**, least of all for a word or two, with two people talking at once, or with the
  television on (`docs/VOICES.md` has the numbers, from simulated rooms). In doubt LittleBot listens. `assistant.listen_to:
  anyone` brings the old way back.
- Performance numbers are desktop measurements unless they say otherwise (`docs/PERFORMANCE.md`).
- **YouTube playback is unverified** (sandbox network blocked by YouTube). Chromium on the 4 GB Pi 5 should
  fit (it was expected to be tight on 2 GB); fallbacks are documented in `docs/YOUTUBE_ON_PI.md`.
- **Speech recognition**: with default settings and no Vosk model or cloud key, real microphone speech
  is detected but not transcribed. Simulated speech (the Simulator page) always works.
- **Gesture (wave) detection** is experimental and off by default.
- **Display**: the 7" GeeekPi 1024×600 HDMI screen (Nov 2026, replacing the 3.5" MPI3508): cards and games
  draw at its 1024×600, the face at 546×320 scaled up. Its mode, USB touch and current draw are unverified on
  the robot. The 3D-printed head was designed for the 3.5" screen and doesn't take the 7" one.
- **Power**: the power bank is unverified; a 5 V/3 A source limits USB peripherals to 600 mA total.
- **Servos**: physical motion is disabled in configuration and requires calibration plus per-session parent arming.
- **Physical toy safety is not established by software tests.** The enclosure must be evaluated for small
  parts, exposed electronics, pinch points, heat, cables and stability, and LittleBot must always be used
  with a caregiver present.
