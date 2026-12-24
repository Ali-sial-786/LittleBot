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
5. **An evening with the TV on:** does it start conversations nobody asked for? The AI page says what it heard and when.
6. **If something isn't right,** the result of the hearing test and these lines say why (no words that were said, only
   times and levels):

   ```bash
   journalctl --user-unit littlebot --since "1 hour ago" | grep -E "live audio|live voice|wake word|audio:|hearing test"
   ```

A robot built from parts starts with [HARDWARE_ARRIVAL_CHECKLIST.md](HARDWARE_ARRIVAL_CHECKLIST.md) instead.

## P1 – measure on the robot

* `scripts/perf_monitor.py` for 30 minutes with the face idle, in a conversation and during a video; fill in the rows that
  still say TO MEASURE in `docs/PERFORMANCE.md`, the sound process among them. `scripts/diagnose.py --section audio`
  measures the ears by themselves in a few seconds.
* `scripts/benchmark_face.py` once on the robot's own screen.
* The text model's speed: `scripts/compare_text_models.py` (`docs/CLAUDE.md` section 6).
* The power bank under load (`docs/POWER.md`).

## P2 – servos (only after P0/P1 and the safety doc)

1. Read `docs/MOTION_SAFETY.md`; build the separate servo supply with a common ground.
2. `scripts/calibrate_servos.py --simulate`, then on hardware with horns removed.
3. Set `motion.physical_enabled: true` (backend still `mock`), calibrate, then `backend: pca9685`.
4. A parent arms motion from the dashboard each session.
5. `python -m littlebot.motion off` switches every PCA9685 output off directly (used by
   `scripts/safe_shutdown.sh --force`); verify it on the real chip during calibration.

## P3 – software improvements

* The word spotter was trained with made-up voices for "Hey LittleBot" and real ones for "stop". If one of you is heard
  less well than the others in the hearing test, that is the next thing to work on.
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
