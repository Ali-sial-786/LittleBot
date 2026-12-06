# Motion module (`littlebot/motion/`)

Servo control for the head (pan `head` + tilt `head_tilt`) and both arms, body language, and the wheels. On v5 the
base's RP2040 drives the wheels and three MG90S servos (servo 0 head, 1 left arm, 2 right arm) over the Pi's UART;
`head_tilt` has no servo and stays simulated (overview: [MOVEMENT.md](../MOVEMENT.md)).
**Simulated by default.** Physical output needs two independent keys (config + parent arming); see
[MOTION_SAFETY.md](../MOTION_SAFETY.md), which also covers wiring, power, setting up the servos and the verification
checklist.

## Files

| File | Contents |
|------|----------|
| `__init__.py` | `create_service(ctx)` -> `MotionController` |
| `controller.py` | `MotionController` (`MotionAPI` + `Service`), the servo-output gate `choose_servo_output()`, scheduler, jobs, leases, stop logic |
| `rp2040.py` | `RP2040Link`: the one UART connection to the base (open once, `PING` probe, whole lines under a lock, replies drained) |
| `drivers.py` | `ServoOutput` protocol; `SimulatedServos` (records angles, fault injection); `RP2040Servos` (`S <n> <deg> <dps>` / `OFF [n]` / `CENTER` on the shared link) |
| `joints.py` | `JointSpec` (limits, joint angle <-> servo angle, normalised positions), validation |
| `interpolation.py` | minimum-jerk segments, duration planning under speed + acceleration limits, brake segments, rate limiter |
| `gestures.py` | gesture library (keyframes in normalised positions) + validation |
| `look.py` | `LookPlanner`: gaze target -> head pan / tilt, the eyes-lead-head-follows rule (pure logic) |
| `body.py` | `BodyLanguage`: conversation events -> face glances / nods and gestures (started by `app/behaviours.py`) |
| `drive.py` | wheels: `DriveBase` protocol, `Drive` (limits, ramps, watchdog, e-stop, pose), `MockDrive`, `RP2040Wheels`, `create_drive()` (opens the link) |
| `__main__.py` | `python -m littlebot.motion off [--port ...]`: `STOP` + `OFF` to the base (used by `scripts/safe_shutdown.sh`) |

## Servo output (key 1) and arming (key 2)

```
create_drive(cfg.drive, physical_enabled)        opens RP2040Link(port) once when drive.backend is rp2040
  physical_enabled false          -> MockDrive  "rp2040 configured but motion.physical_enabled is false"
  no PONG / can't open            -> MockDrive  "the RP2040 base unavailable: ..."
  else                            -> RP2040Wheels(link)

choose_servo_output(cfg.motion, drive)           no I/O of its own
  servo_output == "off"           -> SimulatedServos  "motion.servo_output is off ..."
  physical_enabled == false       -> SimulatedServos  "motion.physical_enabled is false ..."
  drive.backend != "rp2040"       -> SimulatedServos  "motion.drive.backend is not rp2040"
  the base didn't answer          -> SimulatedServos  the drive's note (health DEGRADED)
  else                            -> RP2040Servos(drive.wheels.link)

physical output active:
  motion.physical_armed == false  -> every command refused, servos OFF ("NOT armed")
  armed                           -> commands run; disarm = immediate OFF + halt
```

In simulation the arming setting does not gate the servos. `status()` reports `simulation_only` and `reason`.
Joints whose channel the base has no servo for (`head_tilt`, channel 3) move in the simulation only, even when the
others are live (`status().joints[*].live`).

## Angle conventions

* **Joint angle** (config, API, status, events): degrees 0..180.
* **Servo angle** (what the base is sent) = joint angle, or `180 - joint angle` if `inverted`. The firmware turns
  degrees into pulses (its `us_min` / `us_max`) and clamps to its own `s<n>_min` / `s<n>_max`.
* Hard clamps: commands -> `[min_angle, max_angle]`.
* **Normalised position** (gestures, `status().joints[*].position`): 0 = neutral, +1 = the
  limit named by `positive_toward`, -1 = the other limit. For the arms +1 = fully raised; for
  the head (pan) +1 = looking to the robot's LEFT; for `head_tilt` +1 = looking UP. Default config: `right_arm.positive_toward: min`
  (its angle decreases as it rises). UIs should draw from `position`, not raw angles.

Default joints (`core/config.py::_default_servos`):

| joint | ch | neutral | min..max | max speed | inverted | positive_toward |
|-------|----|---------|----------|-----------|----------|-----------------|
| head | 0 | 90 | 50..130 | 60 deg/s | no | max |
| left_arm | 1 | 20 | 10..150 | 90 deg/s | no | max |
| right_arm | 2 | 160 | 30..170 | 90 deg/s | yes | min |
| head_tilt | 3 (simulated) | 90 | 70..110 | 60 deg/s | no | max |

All joints: `max_accel_dps2: 200`, `soft_margin_deg: 2` (look_at and body
language stay that far inside the limits). Hard ceilings: 180 deg/s, 720 deg/s^2. Any subset of
joints may be configured: gestures and look_at leave missing joints out, and a gesture with nothing left to move
(`nod`) is refused.
## Trajectories

* Every move is a **minimum-jerk** segment (`10t^3 - 15t^4 + 6t^5`), which starts and ends at
  zero velocity and zero acceleration. Duration = the smallest that keeps the peak velocity
  (`1.875 D/T`) <= max speed x keyframe speed x `speed_scale` (x optional `speed_dps` cap)
  and the peak acceleration (`5.77 D/T^2`) <= max acceleration, and never below
  `min_move_seconds`. All joints in a keyframe arrive together.
* **First move / unknown positions**: at start and after an e-stop the joints are *unknown*
  and assumed to be at neutral. The first command energises each joint it uses at that
  assumed angle, holds `settle_seconds` (0.5 s), then eases to the target. Joints a command
  does not use stay de-energised.
* **Safety nets** in every tick: clamp to limits, then a rate limiter (`max_speed x dt x 1.05`).
  If the loop stalls for more than 3 periods, the trajectory is paused (time-shifted)
  instead of jumping. Tests check that the planner alone never triggers the limiter.
* **Smooth stop** (`cancel`, supersede, lease loss): a `BrakeSegment` decays the current
  velocity to zero along a smoothstep with deceleration <= max acceleration. If the running
  segment would stop sooner, it is left to finish.

## Scheduler and jobs

* One asyncio task on the runtime loop. While there is work it ticks at `update_hz`
  (default 50 Hz). With nothing to do it waits on an `asyncio.Event`: **zero ticks when idle**.
* A command becomes a *job* (gesture | move | neutral | homing) that owns a set of joints. A new
  job **supersedes** running or pending jobs on overlapping joints (latest wins). Those jobs
  brake smoothly and their awaiters get `False`. The new job starts once its joints are at
  rest. Jobs on disjoint joints run in parallel (`move_joint("head")` alongside
  `move_joint("left_arm")`). A job is refused if an overlapping job has a higher priority.
* The plan runs at `update_hz`, but a servo's target is sent only when it changed (>= `SEND_EPS_DEG`, 0.2 deg)
  and at most every `SEND_INTERVAL_S` (0.1 s) per servo, with the joint's `max_speed_dps` x `speed_scale` as
  the firmware's ramp speed; the exact final angle at rest is always sent. A resting robot sends nothing.
  `RP2040Servos` writes run on a single-thread executor (`blocking_io = True`) so the loop never blocks on the
  UART.
* The first target after energising (start, after `OFF` or an e-stop) is the pose the joint was energised at:
  the firmware has no position for a limp servo and jumps there.
* `release_when_idle_seconds` (default 10; 0 = hold) sends `OFF <n>` after idling (positions stay
  *known*; the next move re-energises at the same angle).

## Arbitration (`Resource.MOTION`)

Motion never preempts another behaviour's lease:

| MOTION holder | `run_gesture` / `move_joint` / `neutral` (default priority `Priority.ACTIVITY`) |
|---------------|---------------------------------------------------------------------------------|
| nobody / motion itself | take (or upgrade) motion's own lease `owner="motion"`; release when idle; if preempted (e.g. an activity or `preempt_all`) the motion brakes and returns `False` |
| the caller (`owner=` matches) | run under the caller's lease |
| another owner with **higher** priority | **refused** (`False`) |
| another owner with equal/lower priority | run on its behalf (typically the activity that reserved the motors is the caller); stops when that lease ends |

The STOP_ALL return to neutral takes no lease (it is part of stopping), and any new command
supersedes it.

## Stop semantics

| | motion | outputs | latched |
|-|--------|---------|---------|
| `cancel()` | brake where it is (STOP_ALL homing is not aborted) | energised | no |
| `Topics.STOP_ALL` | cancel all, then return energised joints to neutral at `homing_speed_factor` (0.4) if `stop_all_returns_to_neutral` (default true) | energised | no |
| `emergency_stop(source)` | immediate halt; positions become unknown | `all_off()` synchronously in the caller's thread, before anything else | yes |
| `reset_emergency_stop()` | only when idle (else `False`); after a link error it tests the output with `OFF` (else `False`) | stay off until the next command | cleared |
| disarm (`motion.physical_armed` -> false) | immediate halt (physical only) | all off | until re-armed |
| driver / UART exception | -> `emergency_stop("driver_error")`, `system.error` published, health DEGRADED | all off attempted | yes |

The writer checks the e-stop flag inside the same I/O lock that `all_off()` uses, so no servo target can
be sent after an e-stop's `OFF`. The e-stop also stops the wheels (`STOP`).

## API

`MotionController` implements `core.interfaces.MotionAPI`:

| method | notes |
|--------|-------|
| `gestures() -> list[str]` | `core.interfaces.GESTURE_NAMES`: `wave, look_left, look_right, raise_arms, celebrate, dance, shake, nod, nod_small, head_shake, tilt_curious, look_up_think, shrug, perk_up, point_screen, wave_hello, wave_goodbye, arm_wiggle, droop, idle_shift, neutral` |
| `async run_gesture(name, *, priority=None, owner=None) -> bool` | `False` if unknown, refused (estop / not armed / lease / config) or cancelled |
| `async move_joint(joint, angle, *, speed_dps=None, priority=None, owner=None) -> bool` | angle clamped to limits; unknown joint / non-finite angle / speed <= 0 -> `False` |
| `async neutral(*, priority=None, owner=None) -> bool` | all joints to neutral at 60 % speed |
| `look_at(x, y, *, priority=None, owner=None) -> bool` | sync, thread-safe, cheap: head toward a gaze target (view coordinates) once it stays > 0.15 off-centre for 0.4 s; polite (never interrupts a gesture); default priority REACTIVE |
| `cancel()` | thread-safe |
| `emergency_stop(source="unknown")` | thread-safe, synchronous all-off, latched |
| `reset_emergency_stop() -> bool` | thread-safe |
| `status() -> dict` | thread-safe, see below |

`priority` and `owner` are optional keyword extensions to the protocol. Extras:
`gesture_info()` (`[{name, description}]`), `joint_names()`, `specs`, `servos` (the `ServoOutput`), `physical`, `refusal()`,
`drive` (the wheels, `motion/drive.py`), `health()`.

`status()`:
```
{backend: "rp2040"|"simulation", servo_output, physical_enabled, armed, estop, estop_source,
 moving, gesture, simulation_only, reason, refusal, error, outputs_energised, gestures, update_hz,
 driver: {...describe()},
 joints: {name: {angle, target, min, max, neutral, channel, known, energised, position,
                 positive_toward, live, servo_deg}},
 look: {target, off_centre, waiting, follows, camera_on_head},
 drive: {enabled, physical, moving, estop, pose: {x, y, heading}, linear, angular, command, reason, ...}}
```

## Events

| topic | payload | when |
|-------|---------|------|
| `motion.positions` | `{joints: {name: angle}, moving}` | ~`positions_hz` (10 Hz) while moving (including holds within a gesture), once when it stops, at start and on e-stop/disarm |
| `motion.gesture_started` | `{gesture}` | a gesture job begins (after any queued braking) |
| `motion.gesture_finished` | `{gesture, cancelled}` | completed, superseded, cancelled, preempted or e-stopped |
| `motion.estop` | `{active, source}` | latch set (`active: true`) / reset (`active: false, source: "reset"`) |
| `system.error` | `{module: "motion", error, recoverable: true}` | servo output / UART failure |
| `motion.drive` | `{x, y, heading, linear, angular, moving, command, estop, simulated}` | wheels: ~5 Hz while moving, once when stopped |

Subscribed: `system.stop_all`, `settings.changed` (`motion.physical_armed`).

## Configuration (`motion:`)

`physical_enabled`, `servo_output` (`off` | `rp2040`, default `off`; YAML's bare `off` reads as false and
means the same), `update_hz` (5-200), `servos` (per joint: `channel, neutral, min_angle, max_angle,
max_speed_dps, max_accel_dps2, inverted, positive_toward, soft_margin_deg`), `positions_hz`, `speed_scale` (0-1], `min_move_seconds`,
`settle_seconds`, `stop_all_returns_to_neutral`, `homing_speed_factor`,
`release_when_idle_seconds` (default 10), `pack_check_seconds` / `pack_low_volts` / `pack_empty_volts` (the motor
pack's watch, `pack.py`, in `status()["pack"]`), `body_language`, `body_language_gap_seconds`, `idle_motion_seconds`,
`quiet_while_listening` (default true: `body.py` starts no movement of real, armed servos while LittleBot listens
for someone's words; it reads `MotionController.physical` and `refusal()`, and logs one `body language: quiet
while listening: ...` line per listening spell that held something back),
`look: {...}` and `drive: {...}` (see MOVEMENT.md). Invalid values do not crash the app: motion is disabled,
health is FAILED, and `status().reason` explains why. The PCA9685 era's keys (`backend`, `i2c_bus`,
`i2c_address`, `pwm_frequency`, `calibration_file`, `servos.*.min_pulse_us` / `max_pulse_us`) and
`drive.backend: motor_hat` are dropped by `core/config.py::drop_retired_motion_keys` with one warning.

## Testing

* `tests/motion/` (no hardware): the gate, arming, the rate-limited `S` lines, priming, `OFF` on e-stop /
  disarm / release, planner limits, gestures; controller end-to-end with `core.clock.ManualClock` (simulated time,
  so a 10 s gesture runs in milliseconds).
* Inject a clock and a link factory: `MotionController(ctx, clock=ManualClock(), link_factory=lambda port:
  FakeLink())` (`tests/motion/motion_testkit.py`) exercises the full physical path (arming, executor I/O, link
  faults) without hardware. `test_motion_rp2040_wheels.py` runs the real link against a fake base on a pty (not on
  Windows).

## Verified here vs needs hardware

Verified in software: the lines sent to the base, gating, arming, limits, easing, stop semantics, fault latching,
idle behaviour. **Not verified**: the real servos on the base, their range and direction, mechanical limits,
current draw, heat, how a servo behaves on the first energise, and everything in
MOTION_SAFETY.md section 8.
