# Motion safety (wheels and servos)

LittleBot v5 has two wheels and three MG90S micro servos (head pan, left arm, right arm). The RP2040 on the base's
deck drives all of them ([`firmware/base_controller`](../firmware/base_controller/README.md)); the Pi gives it its
orders over one UART line (what the software does with them: [MOVEMENT.md](MOVEMENT.md)). LittleBot is meant for a
~10-month-old child. **Until every step in this document has been done, the motors stay simulated.**

> **Software tests do not establish physical toy safety.** The motion code limits angles, speed and acceleration,
> and it can switch the outputs off. It cannot stop a pinched finger, a swallowed screw, a hot servo or a wiring
> fault. Those depend on the mechanical design, the enclosure, the power wiring and adult supervision. A home-built
> robot is not a certified toy (EN 71 / ASTM F963). Use it only with an adult present and within reach.

---

## 1. How physical motion is gated (two keys)

| Key | Who | Where | Persisted? |
|-----|-----|-------|------------|
| **1. Configuration**: `motion.physical_enabled: true`, plus `motion.drive.backend: rp2040` (set in `config/pi.yaml`) for the wheels and **also** `motion.servo_output: rp2040` for the servos | the person who built and checked the hardware | `config/local.yaml` (git-ignored) | yes |
| **2. Arming**: `motion.physical_armed = true` | a parent, on the dashboard's Camera & drive page (type ARM MOTORS) or at the robot (settings panel, Robot, Motors: Arm, then Yes, arm), each session | settings store | **never**. Every start begins disarmed |

* Every shipped config keeps `physical_enabled: false` and `servo_output: "off"`. Without key 1 the controller uses
  `SimulatedServos` and `MockDrive`: nothing is written to the UART. `status()` reports `simulation_only: true` and a
  `reason` (for example "motion.servo_output is off"), and the dashboard shows the wheels and the servos as
  *Simulated* with that reason.
* With key 1, the base is opened once and asked `PING`. If it does not answer (its switch is off, a wire is loose,
  the wrong port), the wheels and the servos both stay simulated and the dashboard says why ("the RP2040 base
  unavailable: no answer from the base on /dev/ttyAMA0 (is its switch on?)"), health degraded.
* With key 1 and an answering base, the wheels are sent `STOP` and the servos stay limp (the firmware gives them no
  pulse until their first command). Motion commands are refused and nothing is energised until key 2 (arming).
* Disarming stops the wheels and sends `OFF` (every servo limp) immediately, from whichever thread made the change.
  The settings panel on the robot's screen (a 3 second hold, **Robot**, **Motors**) can disarm too, in one tap. It
  can also arm: **Arm**, then **Yes, arm** within 5 seconds, refused during an emergency stop (as on the
  dashboard). The log says `physical motion ARMED from the settings on the screen`. A second tap is less than typed
  words: a child who finds the panel could arm the motors, so keep an eye on it.
* `head_tilt` has no servo on v5. It keeps working in the simulation and on the face (nod), and nothing is ever sent
  to the base for it.
* Motion only ever happens when something explicitly commands it (an activity step, a dashboard button, a gesture,
  body language, the voice). The controller never moves on its own. The only exception is the slow return to neutral
  after a parent's STOP (section 5), which only affects joints that are already energised.

## 2. Wiring

Wire the base exactly as [`hardware/enclosure_v5/WIRING.md`](../hardware/enclosure_v5/WIRING.md) shows. For the
servos that means:

```
 RP2040 (YD-RP2040)                     servos (MG90S: orange = signal, red = +5 V, brown = GND)
 GP14 -------------------------------->  head (pan)     orange      servo 0
 GP15 -------------------------------->  left arm       orange      servo 1
 GP16 -------------------------------->  right arm      orange      servo 2
 Wago C (the converter's 5 V) -------->  all three reds
 Wago D (the converter's ground) ----->  all three browns

 RP2040 GP0 (TX) / GP1 (RX) / GND ---->  Pi pins 10 (RXD) / 8 (TXD) / 6 (GND)   115200 baud, /dev/ttyAMA0
```

* The servos run from the base's 6 x AA pack through its 5 V converter, **never** from the Pi or the UPS HAT. The
  two power systems share only ground, through the UART's GND wire.
* The drive switch (battery -> fuse -> switch) is the real emergency stop: it cuts the wheels, the servos and the
  RP2040 at once. Keep it within the supervising adult's reach.
* On the Pi: `dtparam=uart0=on` in `/boot/firmware/config.txt`, reboot, then
  `python3 scripts/base_test.py ping` answers `PONG littlebot-base 1` (LittleBot stopped: only one program may hold
  the port).

## 3. What the base does, and what the Pi sends

| Pi sends | Firmware does |
|---|---|
| `D <left %> <right %>` | wheel speeds, ramped; it stops them when the lines stop for 0.5 s, when the pack is low (`low_v`) or if its program fails |
| `STOP` | wheels stop |
| `S <n> <deg> <deg/s>` | servo n (0 head, 1 left arm, 2 right arm) to that angle (0..180, clamped to the firmware's `s<n>_min` / `s<n>_max`), moving at that speed |
| `CENTER` | all three servos to 90 (to fit the pinion and the arms; `scripts/base_test.py center`) |
| `OFF [n]` | that servo (or all three) limp: no more pulses |

* The Pi plans every move at 50 Hz (minimum-jerk easing within the joint's speed and acceleration limits) but sends
  a servo's target only when it has changed, at most about 10 times a second per servo, with the joint's
  `max_speed_dps`: the firmware ramps between them. The final resting angle is always sent.
* `inverted: true` is applied on the Pi: the base only ever sees servo degrees.
* The first move after start or after `OFF` first sends the pose the joint is at (its neutral after a start): the
  firmware has no position for a limp servo, so it **jumps** there, at servo speed. Leave the arms near their
  neutral pose when the robot is off so that jump is a small one.
* `motion.release_when_idle_seconds` (default 10; 0 = hold) sends `OFF <n>` for a joint idle that long, to cut holding
  current, heat and buzz. Trade-off: a released arm can be pushed by hand, and on its next move it is re-energised
  at its last known angle; if it was moved meanwhile, it snaps back at servo speed.
* **If the Pi crashes or the UART wire comes off**, the wheels stop by themselves within 0.5 s (the keep-alive), but
  the servos **keep their last position, energised**. The drive switch is the backstop.
* `python -m littlebot.motion off` (what `scripts/safe_shutdown.sh` runs) sends `STOP` and `OFF` to the base.

## 4. Power budget

| Item | Typical | Worst case |
|------|---------|-----------|
| MG90S idle (holding, no load) | ~10 mA | |
| MG90S moving (light arm) | 100-250 mA | |
| MG90S **stall** (blocked, or pushed by a child) | | **~0.7-1 A each** |
| 3 servos all stalled | | **~3 A** |

* The 5 V converter must carry the three servos' stall current plus the RP2040, with margin. Measure Wago C to D
  while the servos move: it must stay within 4.8-5.5 V. A sagging 5 V resets the RP2040 (every servo goes limp, the
  wheels stop) and shows as the base not answering.
* Weak or flat cells sag first under the servos' starting current. The firmware stops the wheels under `low_v`
  (5.8 V); the servos keep working.

### The motor pack (littlebot/motion/pack.py)

The Pi reads the pack's voltage from the base (`B`) every `motion.pack_check_seconds` (60) and keeps the base's
`LOWBAT` lines (before 2026-12-06 it threw them away, so a flat pack only showed as wheels that wouldn't move).

| Reading | Level | What LittleBot does |
|---|---|---|
| 6.6 V and up | OK | nothing |
| under `pack_low_volts` (6.6 V), twice in a row | Low | says "My motor batteries are getting low"; dashboard and the screen's Motors row say Low |
| under `pack_empty_volts` (6.0 V) twice in a row, or the base says `LOWBAT` | Empty | the servos go limp and the motors are **disarmed**, and it says so. Charge the AAs, then arm again |

A level goes back up only 0.3 V above its line. Nothing is said in the middle of a voice chat (the log, the
dashboard's Motors card and the Robot tab still show it).

The log has a line at least every 10 minutes (`grep -a "motor pack" ~/LittleBot/data/logs/littlebot.log`), so the
pack's day can be read afterwards. `data/motor_pack.json` keeps the last reading: at the next start the first reading
is compared with it, and the log (and the dashboard, when it is a drain) says what the pack lost while LittleBot was
stopped. A pack switched off should lose almost nothing; 0.3 V or more means something drains it with the switch off
(a wire before the switch, a short in a damaged holder) or a cell is failing. A fresh charge settling by up to 0.4 V
in its first hours is not counted.

## 5. Stop behaviour

| Action | Triggered by | Motion | Outputs | Latched? | Recovery |
|--------|--------------|--------|---------|----------|----------|
| `cancel()` | activities, body language | decelerates smoothly where it is | stay energised (holding) | no | next command |
| **STOP_ALL** (big STOP) | parent | cancel everything, then return **slowly** to neutral (`homing_speed_factor`, default 40 % of max speed). Only already-energised joints move | energised | **no** | next command |
| `emergency_stop(source)` | dashboard e-stop, `E` on the keyboard, the simulator panel, shutdown, link errors | immediate halt | wheels `STOP`, servos `OFF`, sent synchronously in the caller's thread before anything else | **yes**: every command is refused | Reset on the dashboard once motion is idle. Joints become *unknown*; the next command energises at neutral, settles 0.5 s, then eases to its target |
| Disarm (`motion.physical_armed = false`) | parent | immediate halt | wheels stopped, servos off | until re-armed | arm again |
| UART write error | automatic | halt | `OFF` attempted | yes (`source: driver_error`, `system.error` published, health degraded) | fix the wire; Reset tests the link with `OFF` again |
| LittleBot shutdown | app | `emergency_stop("shutdown")`, then the servos (`OFF`) and the wheels (`STOP`) close, the port last | off | | |
| Pi crash / UART wire pulled | | wheels stop after 0.5 s; servos hold their **last angle** | servos energised | | the drive switch |

STOP_ALL is not latched because it is the routine "calm down" button. Returning slowly to the resting pose leaves the
robot in a known, compact posture. If you prefer the arms to stay where they are, set
`motion.stop_all_returns_to_neutral: false`.

## 6. Setting the servos up

Do this with the child **out of the room**, the horns and arms off for each servo's first power-up, and LittleBot
stopped (`systemctl --user stop littlebot`): `scripts/base_test.py` needs the port to itself.

1. Complete checklist parts **A-C** (section 8).
2. Centre each servo with nothing on it: `python3 scripts/base_test.py center` (all three to 90). Fit the head's
   pinion and the arms so that 90 is the middle of their travel.
3. Find each joint's safe range **slowly**: from the firmware's USB shell (Thonny) or `base_test.py`, send
   `S <n> <deg> 30` a few degrees at a time and stop **5-10 degrees before** any contact, binding, cable strain or
   mechanical stop. `OFF` makes them limp at any point.
   **Easier: `.venv/bin/python scripts/servo_setup.py`** does steps 3 and 4 for you. It wiggles each servo, asks
   which part moved (so swapped arm wires don't matter), has you move the head to straight ahead and to each end,
   and each arm to down and to up, and writes `motion.servos` to `config/local.yaml` (the old file is kept as
   `local.yaml.bak`). The head turns through 36:24 gears, the other way and 2/3 as far as its servo.
4. Write those ranges into `motion.servos` in `config/local.yaml` (`min_angle`, `max_angle`, `neutral`, `inverted`,
   `positive_toward`; the list replaces the built-in one, so list every joint, `head_tilt` included if you want it in
   the simulation). As a second fence, set the firmware's own limits too (`SET s1_min 10`, ..., `SAVE`): the base
   then clamps every angle whatever the Pi sends.
5. Set `motion.physical_enabled: true` and `motion.servo_output: rp2040` in `config/local.yaml`, start LittleBot, and
   check part **D** with the child still absent.

There is no calibration file any more: the joints' angles in the config and the firmware's limits are the whole
calibration. `positive_toward` only describes the joint (the head's + is the robot's LEFT, the arms' + is raised):
if a joint moves the wrong way, flip its `inverted`.

## 7. Mechanical safety

* **Pinch points.** Wherever a moving arm or head approaches the body or another part, a gap closes. Make sure no
  gap that closes can trap a finger. Use generous clearances or fixed shrouds, and check them across the whole
  configured range. The relevant toy standard (EN 71-1 / ASTM F963) is authoritative on gap sizes; this document
  gives no numbers.
* **Torque limits.** An MG90S produces ~1.8-2.2 kg-cm stall torque (about 0.4 kgf at the tip of a 5 cm arm). That
  is small but enough to pinch. Prefer soft, light, rounded arms, a friction clutch or a flexible link so an arm
  yields when held, and mechanical end stops just beyond the software limits. Software limits apply only while the
  software works.
* **Software limits** (always on): hard clamps on angles (`min_angle..max_angle` on the Pi, `s<n>_min..s<n>_max` in
  the firmware), max speed (<= 180 deg/s hard ceiling, defaults 60-90 deg/s), max acceleration (default
  200 deg/s^2), minimum-jerk easing, a pause instead of a jump if the event loop stalls, and gestures with small
  amplitudes at reduced speed that always end at neutral. Wheels: speed and acceleration limits, a 1 s watchdog on
  the Pi and the firmware's 0.5 s keep-alive.
* **Small parts.** Servo horns, horn screws, gears, nuts, magnets and the AA cells are choking hazards. Everything
  must be inside an enclosure that needs a tool to open, fixed with screws (not only glue). The battery door is
  screwed shut.
* **Enclosure.** Cover the servo gears, the boards, the wiring and the battery. Use strain relief on every cable, no
  sharp edges, ventilation for the Pi 5, and a stable base that cannot tip.
* **Heat and wear.** A stalled servo heats up fast and strips its gears. Watch for buzzing, check temperature after
  10 minutes of gestures, and replace worn servos.
* **Hair and clothing** can be caught by a horn or a wheel. Keep them covered.

## 8. Verification checklist

### A. Electrical, power OFF while wiring
- [ ] Wired as `hardware/enclosure_v5/WIRING.md`; Wago A to B and C to D do not beep on continuity.
- [ ] Switched on: A to B reads 7-9.5 V, C to D reads 5 V.
- [ ] The servos' red and brown on Wagos C and D, nothing from the base's battery on the Pi or the UPS.
- [ ] `python3 scripts/base_test.py ping` answers `PONG littlebot-base 1`.

### B. Software (on the Pi, still simulated)
- [ ] `.venv/bin/python -m pytest -q tests/motion` passes.
- [ ] The dashboard's Camera & drive page shows the wheels and the servos as *Simulated* with a sensible reason.

### C. Mechanical pre-check
- [ ] Horns and arms off for each servo's first power-up; `base_test.py center` done, arms fitted at 90.
- [ ] Enclosure design reviewed for pinch points and small parts (section 7).

-> Now find the ranges and set the config (section 6).

### D. Before arming with the child near
- [ ] Every joint's range set, with 5-10 degrees of margin from any contact; the firmware's limits set too.
- [ ] After start the dashboard shows *Live, NOT armed*. Nothing moves before arming.
- [ ] Arm, hold each arm / head button, run every gesture once (child absent). Movements are slow and stay in range.
- [ ] **E-stop test**: e-stop during a gesture makes the servos go limp and the wheels stop at once; commands are
      refused; Reset works; the first move afterwards starts from neutral.
- [ ] **STOP test**: the big STOP halts the gesture and returns slowly to neutral.
- [ ] **Disarm test**: disarming makes the servos go limp at once.
- [ ] **Link test** (arms off): pull the UART's TX wire during a drive. The wheels stop within a second; the servos
      hold. Switch the base off, reconnect, restart.
- [ ] **Restart test**: after restarting LittleBot, motion is disarmed and nothing moves.
- [ ] **Thermal test**: 10 minutes of gestures, servos only warm; the 5 V stays above 4.8 V.

### E. Final (before the child is present)
- [ ] Enclosure closed with screws, no reachable small parts, pinch points re-checked across the full range with the
      arms fitted.
- [ ] An adult supervises whenever motion is armed and can reach the drive switch.
- [ ] Start with the child at a distance; watch the reaction (some babies are startled by movement and servo noise).

Re-run part D after any change to wiring, servos, horns, arms, ranges or motion code.
