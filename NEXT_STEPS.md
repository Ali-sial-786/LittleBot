# LittleBot – next steps (prioritised)

Status of what exists today is in `PROJECT_STATUS.md`. This is the ordered to-do list.

## P0 – try the new version on the robot (2026-12-24)

LittleBot's own ears, its word spotter and the smoother voice were built and measured on a computer, in simulated rooms
([docs/EARS.md](docs/EARS.md)). What only the robot can show, in this order:

1. **Update** as in [docs/PI_SETUP.md](docs/PI_SETUP.md), "Updating" (the first time by hand, from then on with
   `scripts/update.py`).
2. **The hearing test:** dashboard → **Audio & devices** → **Does it hear you while it talks?** It takes a minute. "Good"
   or "fair" is what to expect; do what it suggests if it says "poor".
3. **A conversation:** talk over a long answer; say "stop" in the middle of one; leave it talking for a few minutes with
   nobody saying anything (it must not stop by itself).
4. **Between conversations:** "Hey LittleBot" during a song and during a video; "stop" during a song; "stop the video". A song
   while a card is on the screen: it must not crackle.
5. **Two people at the table** ([docs/ASSISTANT.md](docs/ASSISTANT.md#one-person-at-a-time)), with "Recognise family voices" on:
   one asks LittleBot something while the other goes on talking. Only the first one gets an answer, and only they can talk over
   it. Then the other one says "Hey LittleBot".
6. **A visitor** says "Hey LittleBot, ...": they get their answer, then it asks for their name. The next time it knows them.
7. **An evening with the TV on:** does it start conversations nobody asked for? The Assistant page says what it heard and when.
8. **If something isn't right,** the result of the hearing test and these lines say why (no words that were said, only
   times, levels and how much was whose):

   ```bash
   journalctl --user-unit littlebot --since "1 hour ago" | \
     grep -E "live audio|live voice|wake word|audio:|hearing test|the one it talked with|somebody else"
   ```

A robot built from parts starts with [HARDWARE_ARRIVAL_CHECKLIST.md](HARDWARE_ARRIVAL_CHECKLIST.md) instead.

## P1 – measure on the robot

* `scripts/perf_monitor.py` for 30 minutes with the face idle, in a conversation and during a video; fill in the rows that
  still say TO MEASURE in `docs/PERFORMANCE.md`, the sound process among them. `scripts/diagnose.py --section audio`
  measures the ears by themselves in a few seconds.
* `scripts/benchmark_face.py` once on the robot's own screen.
* The text model's speed: `scripts/compare_text_models.py` (`docs/CLAUDE.md` section 6).
* The power bank under load (`docs/POWER.md`).
* Touchscreen (7" capacitive, USB): should work with no driver; check taps land right and the edge swipes.
* The 7" screen's current draw on the Pi's USB (estimated 0.4-0.7 A): with a 3 A-only supply it is over
  the 600 mA USB limit (`docs/POWER.md` section 2).
* Enclosure: the 3D-printed head in `hardware/` holds the 3.5" screen on the Pi; the 7" screen needs a new
  head (or a separate stand for now).

## P2 – servos (only after P0/P1 and the safety doc)

1. Read `docs/MOTION_SAFETY.md`; wire the servos to the RP2040 base and its 5 V.
2. `scripts/base_test.py center` with the horns off; find each joint's range.
3. Set `motion.servo_output: rp2040` (with `motion.physical_enabled: true`) in `config/local.yaml`.
4. A parent arms motion from the dashboard each session.
5. `python -m littlebot.motion off` sends STOP + OFF to the base directly (used by
   `scripts/safe_shutdown.sh --force`); verify it on the robot.

## P3 – software improvements

* The word spotter was trained with made-up voices for "Hey LittleBot" and real ones for "stop". If one of you is heard
  less well than the others in the hearing test, that is the next thing to work on.
* Whose words are whose is told by the voices alone. How many faces the camera sees, and which way somebody looks, would say
  more about whether somebody is talking to LittleBot.
* Dashboard: drag to reorder the approved videos (up and down buttons exist).
* Gestures: the wave detector is experimental – collect real (non-recorded) tuning feedback before
  enabling `vision.gestures_enabled` by default.
* More activities as she grows (the YAML format is documented in `docs/ACTIVITY_GUIDE.md`;
  parent-written scripts go in `data/activities/`, `python -m littlebot.activities` validates them).
* Melodies are simple arrangements; refine any that sound off on the real speaker.
* Enclosure: evaluate small parts, exposed electronics, pinch points, heat, cable routing, stability and
  battery safety before the child plays with it unsupervised **at any distance** (it must always be supervised).

## How to resume development in a new Claude Code session

```text
Read PROJECT_STATUS.md, NEXT_STEPS.md, ARCHITECTURE.md and docs/DEV_CONVENTIONS.md in the LittleBot
repo, run `.venv/bin/python -m pytest -q`, then continue with the highest-priority unfinished item in
NEXT_STEPS.md. If I pasted output from the robot, start with that.
```
