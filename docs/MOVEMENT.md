# Movement: head, arms, body language and (later) wheels

v5's base drives two wheels and three servos (head pan, left arm, right arm) from one RP2040 on the Pi's UART.
Everything below also runs simulated, and does until the config says otherwise. **Physical motion stays off** until
you go through [MOTION_SAFETY.md](MOTION_SAFETY.md): the config switches (`motion.physical_enabled`, and
`motion.servo_output: rp2040` for the servos) and a grown-up arming the motors on the dashboard after every start.
Nothing here loosens those rules.

## What is ready

| Part | Where | Today, without motors |
|---|---|---|
| Pan/tilt head + two arms | `littlebot/motion/` (controller, joints, gestures) | simulated until `motion.servo_output: rp2040`; the desktop simulator panel draws them, the Camera & drive page moves them. v5 has no tilt servo: `head_tilt` is simulation only |
| `look_at(x, y)`: the head follows a person | `motion/look.py` + `MotionController.look_at` | the simulated head turns toward a face the camera sees |
| Conversation gestures | `motion/gestures.py` | nod, head shake, curious tilt, thinking look, shrug, perk up, point at the screen, hello / goodbye waves, happy wiggle, sad droop, tiny idle shift (+ the old wave, look left/right, raise arms, celebrate, dance, shake) |
| Body language | `motion/body.py` (started by `app/behaviours.py`) | **the face part works now**: eyes look at you while listening, glance up while thinking, nod at the end of sentences |
| Wheels | `motion/drive.py` | the drive base with a pose (x, y, heading); v5's RP2040 base (`RP2040Wheels`), the dashboard's Camera & drive page, the voice (`skills/wheels.py`) |

## The joints

| Joint | What it does | + direction (normalised +1) | Default channel / range |
|---|---|---|---|
| `head` | head **pan**: turn left / right (the name stays `head` so old configs and activities keep working) | the robot's LEFT | 0 / 50..130°, neutral 90 |
| `head_tilt` | head **tilt**: look up / down | UP | 3 (no servo on v5: simulated) / 70..110°, neutral 90 |
| `left_arm` | left shoulder | raised | 1 / 10..150°, neutral 20 |
| `right_arm` | right shoulder (mounted mirrored) | raised | 2 / 30..170°, neutral 160 |

Every joint has its own speed and acceleration limit (`max_speed_dps`, `max_accel_dps2`), moves on a
minimum-jerk curve (starts and stops gently, never a jerk), is hard-clamped to `min_angle..max_angle`
and has **soft limits** `soft_margin_deg` (2°) inside those that look_at and body language never
cross. Gestures are written in normalised positions (0 = neutral, ±1 = the limits) and stay within 85 %
of each range at reduced speed, so they follow whatever ranges the config sets.

A robot can have any subset of these. Without a tilt servo, list the other three under
`motion.servos` (it replaces the whole list): gestures then simply leave the tilt out, `nod` is refused
(the face still nods), and look_at uses the pan only.

## Body language

`motion.body_language: true` (default). It listens to the conversation and moves the eyes and, once
there are servos, the head and arms:

| When | Face (works now) | Movement |
|---|---|---|
| listening / the person talks | eyes look at the person (the face the camera tracks, else the centre) | simulated servos: `perk_up` (head lifts a little, arms twitch), then the head follows the person. **Real servos: nothing** (quiet while listening, below) |
| the person finished | a small face nod ("got it") | |
| thinking | eyes glance up and to the side (again every 3 s) | `look_up_think` |
| speaking | a face nod at the end of each sentence and of the answer | `nod_small`; a sentence's expression: celebrating -> `celebrate`, happy / excited -> `arm_wiggle`, curious -> `tilt_curious`, sad -> `droop`, confused -> `head_shake`, surprised -> `perk_up` |
| a card appears on the screen | | `point_screen` (an arm points at it) |
| you talk over LittleBot | eyes look at you | stops, smoothly back to neutral |
| the chat ends | eyes go back to their own wandering | neutral pose |
| nothing going on | (the eyes follow faces as before) | the head follows a face it sees; a tiny `idle_shift` about every `idle_motion_seconds` |

Rules it keeps: at most one gesture (and one face nod) per `body_language_gap_seconds` (1.5 s); its
movements run at the lowest priority (`Priority.AMBIENT`), so an activity, a game, a video, the
parent's dashboard or anyone holding the motors wins at once; nothing moves during an emergency stop;
it is quiet while LittleBot sleeps, plays a video / an activity or runs a game. Without motion it costs
nothing beyond the face calls.

It understands both voice pipelines: the new assistant's `assistant.*` events and the robot state
(`LISTENING` / `THINKING` / `SPEAKING`) that the live voice and the older chat set.

### Quiet while listening

`motion.quiet_while_listening: true` (default). The servos sit a few centimetres from the microphone, and a
servo that moves is heard by it (and by speech-to-text) over whoever is talking. So while LittleBot listens for
someone's words, **real servos start no movement**:

* **From** the wake word (the `LISTENING` state, the assistant's `listening` / `hearing` phases) **until** their
  turn has been heard (`assistant.heard`, or the state moving on to `THINKING` / `SPEAKING`). The assistant's early
  "thinking" (it starts on an answer when they are probably done, before their turn has ended) still counts as
  listening. The wait for a follow-up question after an answer is listening too.
* **Held back:** `perk_up` and every other gesture (a card's `point_screen`, the closing `nod_small`), the head's
  turns toward the person, the return to rest after you talk over it.
* **A gesture of its own that is under way** when listening starts (the end of an answer, you talking over it) is
  stopped where it is, smoothly (the controller brakes it in well under half a second). The joints go back to rest
  once you have been heard. A head turn that already started finishes (it takes about half a second).
* **The servos go limp** for the spell (no pulses: `MotionController.relax`, the log says `servos released
  (LittleBot is listening)`). A servo that only holds its place still draws current and can hum; limp, it is
  silent. The arms hang at rest and the head's gears hold it where it is; the first movement afterwards
  re-energises them where they were left.
* **Still there:** the eyes look at the person and follow them, the face's nods and glances. While LittleBot thinks
  and speaks it moves as before.
* **Only real servos that would move.** Simulated servos make no noise, so the simulator and the dashboard's
  drawing keep the whole act (`perk_up` included); servos nobody armed don't move anyway.
* Not covered: what a grown-up starts on the dashboard, an activity's own gestures, and the wheels ("drive forward"
  keeps driving while it listens for the next thing).

The log has one line per listening spell in which something was held back:

```
body language: quiet while listening: kept still for 3.4 s (held back: head follow, perk_up)
```

`grep -a "quiet while listening" ~/LittleBot/data/logs/littlebot.log | tail -20` shows them. No line after a wake
word means nothing was held back: the servos are simulated or not armed, the setting is off, or nothing wanted to
move. `motion.quiet_while_listening: false` (in `config/local.yaml`, then restart) brings the old behaviour back.

Holding still does not make a servo silent, and it is not free: a servo that holds its position draws current from
the motor pack all the while (the AAs were found empty a day after a full charge, 2026-12-06). So the servos go limp
`release_when_idle_seconds` (10) after their last movement and are powered again for the next one (which starts half
a second later, `settle_seconds`). The arms then hang where gravity puts them, and the head's gears keep it about
where it was; the first move after a rest starts with a small jump. `motion.release_when_idle_seconds: 0` keeps them
holding (and humming, and draining the pack).

## look_at: eyes lead, the head follows

`ctx.motion.look_at(x, y)` takes the same coordinates as the face and vision (0..1, 0.5/0.5 = the
centre, x toward the screen's right = the robot's left, y down). The eyes take every small shift at
once; the head turns only when the target stays more than `follow_offset` (0.15 of the view) away for
`follow_after_seconds` (0.25 s), and then turns `gain` (85 %) of the way, so it settles in one or two
steps without overshooting. The camera sits in the head's top pod (`camera_on_head: true`), so the
person drifts back to the middle of the picture as the head turns. On the desktop simulator
(`config/simulation.yaml`) the camera does not turn with the drawn head, so there
`camera_on_head: false`: x/y are then directions from the body and the head turns to them. Look moves
never interrupt a gesture and any other command on the head replaces them.

## When the servos are wired

1. **Read [MOTION_SAFETY.md](MOTION_SAFETY.md)** and wire as `hardware/enclosure_v5/WIRING.md` shows: the
   servos' signal wires on the RP2040's GP14 (head, servo 0), GP15 (left arm, 1) and GP16 (right arm, 2), their
   power from the base's 5 V (never the Pi). `python3 scripts/base_test.py center` centres them for fitting the
   pinion and the arms.
2. Find each joint's safe range (MOTION_SAFETY.md section 6) and list the joints under `motion.servos` in
   `config/local.yaml` (example in `config/default.yaml`) if the built-in ranges don't fit.
3. Set `motion.servo_output: rp2040` (and `motion.physical_enabled: true`, which the wheels already need) in
   `config/local.yaml`, restart, and arm the motors on the dashboard's Camera & drive page (type ARM MOTORS; never
   remembered across restarts). The servos use the wheels' UART and the same arming. The emergency stop (dashboard,
   `E` on the keyboard, the simulator panel) stops the wheels, makes every servo limp and latches.
4. Try the arm / head buttons and the gestures on the Drive card, then a chat. If the head feels too lively, lower
   `motion.look.speed`, raise `follow_after_seconds`, or set `motion.body_language: false`.

## Wheels

`littlebot/motion/drive.py` has the drive base, owned by the motion controller (`ctx.motion.drive`) so
the emergency stop, the parent's STOP, arming and shutdown already cover it:

* `await drive(linear_mps, angular_dps, duration_s=None)`, `await turn(degrees)` (+ = left),
  `await forward(meters)` (negative = back), `stop()`, `status()` (pose in metres / degrees from the
  start: x forward, y left, heading + = turned left).
* Safety: refused unless `motion.drive.enabled`; real wheels also need `motion.physical_enabled` and a
  parent's arming, exactly like the servos (the simulated base needs no arming: nothing can move). Speeds
  are clamped to `max_linear_mps` / `max_angular_dps` (hard ceilings 0.5 m/s, 180°/s) and ramp within
  the acceleration limits. An open-ended `drive()` stops by itself unless it is sent again within
  `watchdog_seconds` (1 s); no command runs longer than `max_duration_seconds`; a stalled control loop
  stops the wheels. The e-stop cuts them at once and latches.
* It publishes `motion.drive` events and the Camera & drive page shows the pose once it is enabled.

**v5's real wheels: `RP2040Wheels`** (`motion.drive.backend: rp2040`, set in `config/pi.yaml`). It talks to the
base's RP2040 over the Pi's UART (`port: /dev/ttyAMA0`, firmware/base_controller): `set_velocity` sends
`D <left %> <right %>`, each wheel's speed as a share of the firmware's `top_speed_mm_s` (350); `stop` sends
`STOP`. The firmware ramps the wheels, keeps their speeds with the encoders and stops them when the lines stop for
0.5 s (the keep-alive). At start the driver asks `PING` (the link it opens, `littlebot/motion/rp2040.py`, is the one the servos use too): no answer (switch off, wires loose) and the simulation
takes over, with the reason on the dashboard. `wheel_base_m: 0.185` is v5's track. Real wheels also need
`motion.physical_enabled: true` in `config/local.yaml` (every shipped config keeps it false) and a parent arming
them on the Camera & drive page each time LittleBot starts. Nothing else may hold the UART meanwhile
(`scripts/base_test.py` needs LittleBot stopped).

**Driving from the dashboard:** the Camera & drive page (`static/js/pages/drive_panel.js`): the live view beside a
pad. Holding a button (or W A S D / the arrow keys; two at once drive an arc) sends `POST /api/motion/drive`
`{linear, angular}` (shares of the speed limits) every 250 ms; letting go sends `/api/motion/drive/stop`, and the
drive's watchdog stops the wheels within a second if the page goes quiet (a locked phone, a lost Wi-Fi). Quick
moves: `/api/motion/drive/move` `{meters}` and `/api/motion/drive/turn` `{degrees}`. A speed slider, the pose
since start and the emergency stop are on the same card. A refused move answers 409 with the reason ("not armed").
The Motors card above it shows whether the wheels and the servos are Live or Simulated (and why), the arming switch,
the emergency stop and its reset; the Arms & head card below has hold-to-move buttons per joint (`POST
/api/motion/hold` `{joint, direction}`, sent again every 300 ms; the joint stops when they stop), the neutral pose
and the gestures.

**Driving by voice:** `littlebot/skills/wheels.py`: `drive_distance` (cm, forward / backward; 30 cm when not
said, at most 2 m), `turn` (degrees, left / right as LittleBot sees it; 90 when not said), `stop_moving`. A move
starts in the background as the answer is spoken; a locked or switched-off base gets a plain answer ("a grown-up
unlocks my wheels on the dashboard").

## Config keys (`motion:`)

| Key | Default | Meaning |
|---|---|---|
| `servos.<joint>` | see the table above | `channel, neutral, min_angle, max_angle, max_speed_dps, max_accel_dps2, inverted, positive_toward, soft_margin_deg` (channel = the base's servo 0, 1, 2; others stay simulated) |
| `servo_output` | `off` | `off` (simulated) or `rp2040` (the base's servos; also needs `physical_enabled` and arming) |
| `body_language` | `true` | the body-language module on / off |
| `body_language_gap_seconds` | `1.5` | at most one gesture (and one face nod) this often |
| `idle_motion_seconds` | `90` | a tiny idle shift about this often (0 = never) |
| `quiet_while_listening` | `true` | real servos start no movement while LittleBot listens for someone's words (see "Quiet while listening") |
| `release_when_idle_seconds` | `10` | the servos go limp this long after the last movement (0 = they keep holding: they hum and drain the motor pack) |
| `pack_check_seconds` / `pack_low_volts` / `pack_empty_volts` | `60` / `6.6` / `6.0` | the motor pack's watch (see docs/MOTION_SAFETY.md, "The motor pack") |
| `look.camera_on_head` | `true` | camera in the head (x/y relative to where it points) or fixed to the body |
| `look.fov_h_deg` / `fov_v_deg` | `70` / `45` | the camera's field of view |
| `look.follow_offset` / `follow_after_seconds` | `0.15` / `0.25` | when the head follows |
| `speed_boost` | `1.0` (`1.6` on the Pi) | 1 to 2.5: the head and arms move this many times faster than their `max_speed_dps` / `max_accel_dps2` (never over 300 deg/s) |
| `drive.swap_wheels` | `false` (`true` on the Pi) | the base's left output drives the right wheel: set it when the robot turns right for "left" |
| `look.gain` / `settle_seconds` / `speed` | `0.85` / `0.4` / `1.0` | how far, how often, how fast (`speed`: share of the head's `max_speed_dps`) |
| `look.pan_gear_ratio` | `1.5` | servo degrees for one degree of the head (v5's 36:24 head gears; `1.0` = no gears). Too low: the head needs several small turns to face someone and keeps shifting; too high: it overshoots |
| `drive.enabled` | `false` | wheels off |
| `drive.backend` | `mock` | `mock` or `rp2040` (v5's base; `config/pi.yaml`) |
| `drive.port` | `/dev/ttyAMA0` | the base's UART (the servos share it) |
| `drive.max_linear_mps` / `max_angular_dps` | `0.15` / `60` | speed limits |
| `drive.max_linear_accel_mps2` / `max_angular_accel_dps2` | `0.3` / `180` | ramps |
| `drive.cruise_linear_mps` / `cruise_angular_dps` | `0.10` / `45` | speeds for `forward` / `turn` |
| `drive.watchdog_seconds` / `max_duration_seconds` | `1.0` / `10` | auto-stop |
| `drive.update_hz` / `publish_hz` / `wheel_base_m` | `20` / `5` / `0.12` | control loop, events, geometry |

The arming rules (`physical_enabled`, `servo_output`, `motion.physical_armed`): see MOTION_SAFETY.md and
docs/modules/motion.md. Old keys (`backend`, `i2c_*`, `pwm_frequency`, `calibration_file`, the servos'
`min_pulse_us` / `max_pulse_us`) are ignored with a warning.

## Trying it on the simulator

* `python -m littlebot` (desktop): the side panel draws the head (pan and tilt) and arms. On the
  dashboard (http://127.0.0.1:8765), **Camera & drive** has the arm / head buttons, the gestures and the
  emergency stop; **Simulator** lets you place a pretend face (the head follows it) and pretend to speak
  (listening, thinking and speaking drive body language).
* Tests (no hardware, no sleeping):
  `.venv/bin/python -m pytest -q tests/motion` - `test_motion_head_tilt.py` (limits, easing, subsets),
  `test_motion_look.py` (mapping and the eyes-lead timing), `test_motion_new_gestures.py`,
  `test_motion_body.py` (bus events -> face / gestures, rate limits, e-stop),
  `test_motion_drive.py` (pose, limits, watchdog, gate).
