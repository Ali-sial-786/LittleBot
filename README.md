# LittleBot 🤖

A small, gentle, expressive companion robot for a young child: big animated eyes, songs and
scripted developmental play with a caregiver, parent-approved videos, an AI voice for the family ("Hey
LittleBot"), and a phone-friendly parent dashboard. Built for a Raspberry Pi 5 (4 GB; 2 GB also works) with a
7" 1024×600 touch screen (HDMI), USB camera, USB microphone and USB speaker, and future head/arm servos.

> **LittleBot is a supervised prototype.** It is not a babysitter, not a child-safety device and not
> a substitute for a caregiver. Software tests do not establish physical toy safety
> (see `docs/MOTION_SAFETY.md` and `HARDWARE_ARRIVAL_CHECKLIST.md`).

**Honest status:** LittleBot runs on a Raspberry Pi 5 with a real screen, camera, microphone and speaker, and in a
desktop simulation, with more than 8,300 automated tests. What was changed last, above all how it hears you while it talks
(`docs/EARS.md`), has been measured in simulated rooms and on recordings, not yet on the robot. See
**`PROJECT_STATUS.md`**.

![LittleBot expressions](docs/images/expressions.png)

| Desktop simulator | Parent dashboard (phone) |
|---|---|
| ![Simulator window](docs/images/simulator.png) | <img src="docs/images/dashboard-phone.png" width="260" alt="Dashboard on a phone"> |

## Quick start (desktop simulation)

```bash
git clone <this repo> LittleBot && cd LittleBot
python3 -m venv .venv && . .venv/bin/activate
pip install -e ".[vision,audio,dev]"        # Linux: also `sudo apt install libportaudio2 espeak-ng`
                                             # add ",live,local-stt" for live voice and the wake word (or ".[all]")
python -m littlebot                          # face window + simulator panel + dashboard
```

Then open **http://127.0.0.1:8765** and enter the one-time **setup code** shown on LittleBot's screen
(and in the console) to create the parent password.

Other ways to run it:

```bash
python -m littlebot --mode offline     # no internet, keys, camera or mic needed
python -m littlebot --demo             # loop the face demo sequence
python -m littlebot --headless         # dashboard only, no window
python -m littlebot --lan              # let phones on your home Wi-Fi reach the dashboard (opt-in)
python -m littlebot --mode pi          # on the Raspberry Pi (fullscreen, real USB devices)
python scripts/face_preview.py         # just the face, nothing else
```

Mode differences (camera, microphone, voice, cloud) are in `ARCHITECTURE.md`; all settings live in
`config/*.yaml` (override per machine in the git-ignored `config/local.yaml`, or with
`LITTLEBOT__SECTION__KEY=value` environment variables) — no code edits needed.

### In the face window

Press **H** for the full list. Highlights: **1–0 / J K L V** expressions, **B** blink, arrows gaze,
**P** peekaboo, **C** caregiver "done", **SPACE** talk to LittleBot (like "Hey LittleBot"), **W** wave, **X** STOP everything,
**E** motion emergency stop, **G** debug overlay, **F** fullscreen, **M** demo, **Q** quit.
In simulation, **click** the face to put a pretend person there (the eyes follow), right-click to
remove them.

## What's inside

| Area | Highlights |
|---|---|
| **Face** | 14 expressions, natural blinking, gaze tracking, breathing, speaking/listening/thinking animations, hearts/sparkles/confetti, sleeping; likes being touched: it giggles, winks, follows a finger with its eyes and enjoys being stroked; ~1 ms per frame on a desktop. |
| **Activities** | 43 short, caregiver-assisted activities for 6 months – 5 years: peekaboo, clapping, waving, animal sounds, first words, musical turn-taking, imitation, hide-the-toy, 10 public-domain songs, colours, shapes, counting, letters, body parts, matching, memory, movement and dancing, stories, feelings, problem-solving, pretend play. No scoring, no "diagnosis". Write your own in YAML (`docs/ACTIVITY_GUIDE.md`). |
| **Parent dashboard** | Phone-first web app: status, big STOP, activities with caregiver prompts, approved videos and limits, face controls, child profile, the Assistant (type to it, its voices, what the AI may know, ChatGPT and live voice), privacy switches, motion simulator, devices, simulator. Setup-code first run, hashed password, CSRF protection, localhost-only unless you opt in. |
| **Videos** | Parent allowlist of YouTube videos/playlists played through YouTube's official embedded player, with session/daily limits, no autoplay into unapproved content, off by default under 18 months. |
| **One person at a time** | With several people talking LittleBot only picks up **the one who said "Hey LittleBot"**, until the conversation is over or somebody else says it: a network of its own follows that voice, also while others talk at the same time, and (opt-in) voiceprints check it, all on the robot. What others say isn't answered, doesn't interrupt it and isn't sent anywhere. Somebody whose voice is completely new gets their answer first; then it asks for their name and knows them the next time (`docs/VOICES.md`). |
| **Hearing** | LittleBot hears you **while it talks, sings or shows a video**: its own echo canceller, a small neural network trained for this and its own word spotter for "Hey LittleBot", "stop", "wait" and "be quiet", all on the robot and in plain numpy. A one-minute hearing test for your room. No thresholds to tune (`docs/EARS.md`). |
| **Sound** | Gentle synthesised sound effects and melodies, espeak-ng voice (Piper / OpenAI optional), the voice of a conversation repaired when the Wi-Fi loses a piece of it, hard volume ceiling, nothing recorded or stored. |
| **Camera** | Local face detection (YuNet, Haar fallback) at reduced resolution; eyes follow the child; wakes when someone arrives; no recognition, no images stored or sent. |
| **AI voice (the assistant)** | LittleBot's voice: say **"Hey LittleBot"** (heard on the robot, offline) and ask anything: the weather, timers, reminders, lists, music, videos, the smart home, games, facts, recipes. Fast streaming speech-to-text (Deepgram) hears when you've finished, **one Claude call** (Haiku 5.5, with Haiku 4.5 and ChatGPT behind it) talks, uses LittleBot's tools, sets its face and puts a card on the screen, and a natural streaming voice (Cartesia) starts talking within about a second. Every sentence is checked in code before it is said (grooming, personal-info questions to a child, dangerous instructions, sexual content, gore, self-harm, slurs, a child's medicine dose). Worrying words ("help", "he swallowed a coin") alert the parents and get a calm, grown-up answer; personal details are taken out before anything goes to the cloud; children who talk to it get short, simple answers for their age; a daily request cap. Nothing is recorded. See `docs/ASSISTANT.md`. |
| **Its own ears** | LittleBot hears you **while it talks, sings or plays a video**: software of its own takes what the speaker plays out of what the microphone hears, on the robot. Talk over it and it stops within about half a second and has heard you from your first word; "stop" and "wait" stop it however short they are. See `docs/EARS.md`. |
| **Live voice (GPT-Live)** | ChatGPT's own real-time voice on the parent's ChatGPT plan: what the wake word starts while the assistant's keys (Deepgram + Cartesia) aren't set, and a parent can start it from the dashboard. Time limit and idle hang-up; what it says is checked against the same safety rules while it speaks (a hit cuts it off and alerts the parent). Uses undocumented OpenAI endpoints (`docs/CHATGPT.md`). |
| **Looks after itself** | Notices what is wrong with it (no microphone, no internet, a weak power supply, a full card ...) and says what to do, on the dashboard and by voice; restarts when it hangs; brings its face back when the desktop restarts; copies its settings every day and repairs a damaged database from the last copy; is quieter and darker at night if you want; `scripts/update.py` updates it with a backup first and a way back. |
| **Motion** | Head + two arms in simulation: gestures, smooth limited motion, latched emergency stop. Real servos stay disabled until wired, calibrated and armed by a parent. |
| **3D-printable body** | Two parametric OpenSCAD enclosures with ready-to-print STLs: v1 "TV head" (compact, 11 parts) and v2 "companion" (35 cm character with LED ears, camera pod and a wheel-ready base). Both include automated interference / pinch checks (`hardware/README.md`). |

## Testing

```bash
.venv/bin/python -m pytest -q          # about 9 minutes; no hardware, network or keys needed
```

GitHub runs them for every pull request and every change on the default branch (`.github/workflows/tests.yml`).

## Documentation map

| Document | What it covers |
|---|---|
| `PROJECT_STATUS.md` | What works, what is mock-tested, what awaits hardware |
| `NEXT_STEPS.md` | Prioritised remaining work + the prompt to resume development |
| `HARDWARE_ARRIVAL_CHECKLIST.md` | Step-by-step for the day the parts arrive |
| `ARCHITECTURE.md` | Design and module interactions |
| `docs/PI_SETUP.md`, `docs/DISPLAY_SETUP.md`, `docs/POWER.md` | Raspberry Pi installation, the 480×320 screen, power |
| `docs/TROUBLESHOOTING.md`, `docs/PERFORMANCE.md` | Fixing problems, measuring the Pi |
| `docs/DASHBOARD_GUIDE.md`, `docs/ACTIVITY_GUIDE.md` | For parents |
| `docs/AI_SAFETY.md`, `docs/MOTION_SAFETY.md`, `docs/YOUTUBE_ON_PI.md` | Safety and feasibility notes |
| `docs/ASSISTANT.md`, `docs/ASSISTANT_SPEECH.md` | The AI voice: turning it on, how a conversation goes, keeping the family safe, settings, troubleshooting |
| `docs/EARS.md` | How LittleBot hears you while it talks: the hearing test, what to do when it doesn't hear you, how it was made and measured |
| `docs/CHATGPT.md` | Sign in with ChatGPT and live voice: setup, safety, privacy, troubleshooting |
| `docs/CLAUDE.md` | Claude (Anthropic API key) as the text model for cards and hand-offs, with ChatGPT behind it: key, switch, cost, measuring |
| `docs/CALLS.md` | Video calls through WhatsApp on the robot's screen: linking, what to say, when it shuts down, privacy (not tried on the robot yet) |
| `docs/TRAFFIC.md` | "How long to get to work?": live driving times from TomTom (a free key) or Google Maps, saved places, what it costs, privacy (not tried on the robot yet) |
| `docs/REMOTE.md` | The dashboard away from home through Tailscale: setting it up, phones, Data saver, why Funnel is refused (not set up on the robot yet) |
| `docs/VOICES.md` | Voices: several people in the room, knowing who is talking, meeting somebody new (opt-in, on the robot); setup, privacy, how well it works, troubleshooting |
| `docs/DEV_CONVENTIONS.md`, `docs/modules/*.md` | For developers |
| `hardware/README.md` | The two 3D-printable enclosures: parts, hardware lists, assembly, safety |

## Keys for the AI voice

The AI voice needs a `DEEPGRAM_API_KEY` (speech-to-text), a `CARTESIA_API_KEY` (the voice) and an
`ANTHROPIC_API_KEY` (Claude, the brain). Paste them on the dashboard's **Keys** page (More → Keys), or put them
in `.env` (copy `.env.example`). These are separate, paid developer accounts: a Claude.ai / Claude Code
subscription does not include API access. Keys stay on the robot and are never shown in the dashboard. Nothing
goes to the cloud until **Cloud communication** is on in Privacy. Until the speech keys are set, the wake word
starts GPT-Live instead.

No Anthropic key? On the Assistant page, **Sign in with ChatGPT** to use your own ChatGPT plan as the brain
and for live voice. It is unofficial (undocumented OpenAI endpoints that may change) and counts against your
plan's limits. See `docs/ASSISTANT.md` and `docs/CHATGPT.md`.
