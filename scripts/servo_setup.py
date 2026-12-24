#!/usr/bin/env python3
"""LittleBot v5: teach LittleBot its own head and arms (a guided setup, about 3 minutes).

The servos' horns can be fitted at any angle, the head turns through gears (36:24, so it turns the other way
and less than its servo), and the two arm servos are mirror images of each other. So the angles that mean
"straight ahead", "arm down" and "arm up" differ from robot to robot. This asks you to move each part to those
places and writes what it learns to ``config/local.yaml`` (``motion.servos``), which the app then uses.

    systemctl --user stop littlebot
    cd ~/LittleBot && .venv/bin/python scripts/servo_setup.py
    systemctl --user start littlebot

At each question type one of these and press Enter:

    +   or  -       move a little (5 degrees)
    ++  or  --      move more (15 degrees)
    a number        go straight to that servo angle (0 to 180)
    y               yes, this is the place

``q`` stops at any point: nothing is written, the servos go limp.
"""

from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path
from typing import Any, Callable

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(REPO_ROOT))

SMALL, BIG = 5.0, 15.0
MOVE_DPS = 45  # how fast the servos move during the setup: slow enough to watch
WIGGLE_DEG = 12.0
PARTS = {"h": "head", "l": "left_arm", "r": "right_arm"}
SAY = {"head": "the head", "left_arm": "the LEFT arm", "right_arm": "the RIGHT arm"}
# Speeds written with the angles (servo degrees a second; the head turns 2/3 as fast as its servo).
SPEEDS = {"head": (120.0, 400.0), "left_arm": (150.0, 400.0), "right_arm": (150.0, 400.0)}
HEAD_TILT = {"channel": 3, "neutral": 90, "min_angle": 70, "max_angle": 110, "max_speed_dps": 60, "max_accel_dps2": 200}


class Quit(Exception):
    pass


# ----------------------------------------------------------------------------- the sums (no robot needed)
def clamp(v: float, lo: float = 0.0, hi: float = 180.0) -> float:
    return max(lo, min(hi, float(v)))


def nudge(angle: float, text: str) -> tuple[float, bool]:
    """What an answer does: (the new angle, is this the place). An answer that isn't understood changes nothing."""
    t = text.strip().lower()
    if t in ("q", "quit", "exit"):
        raise Quit
    if t in ("y", "yes", "ok"):
        return angle, True
    steps = {"+": SMALL, "-": -SMALL, "++": BIG, "--": -BIG}
    if t in steps:
        return clamp(angle + steps[t]), False
    try:
        return clamp(float(t)), False
    except ValueError:
        return angle, False


def _whole(v: float) -> int | float:
    return int(v) if float(v) == int(v) else round(float(v), 1)


def joint(channel: int, neutral: float, end_a: float, end_b: float, positive_end: float, name: str) -> dict[str, Any]:
    """A ``motion.servos`` entry in plain servo angles (never ``inverted``): the limits are the two ends, widened by
    a degree where the resting place sits on one (the app needs min < neutral < max)."""
    lo, hi = min(end_a, end_b, neutral), max(end_a, end_b, neutral)
    if hi - lo < 10:
        raise ValueError(f"{SAY[name]}: the two ends are less than 10 degrees apart ({lo:g} and {hi:g})")
    neutral = clamp(neutral, 1.0, 179.0)
    lo, hi = min(lo, neutral - 1.0), max(hi, neutral + 1.0)
    speed, accel = SPEEDS[name]
    return {"channel": int(channel), "neutral": _whole(neutral), "min_angle": _whole(lo), "max_angle": _whole(hi),
            "max_speed_dps": _whole(speed), "max_accel_dps2": _whole(accel), "inverted": False,
            "positive_toward": "max" if positive_end >= neutral else "min"}


def head_joint(channel: int, front: float, left_end: float, right_end: float) -> dict[str, Any]:
    """The head: rest = straight ahead; + = toward the robot's own left."""
    if (left_end - front) * (right_end - front) >= 0:
        raise ValueError("the head's left and right ends are on the same side of straight ahead")
    return joint(channel, front, left_end, right_end, left_end, "head")


def arm_joint(channel: int, name: str, rest: float, top: float) -> dict[str, Any]:
    """An arm: rest = hanging down; + = raised."""
    return joint(channel, rest, rest, top, top, name)


def merge(local: dict[str, Any] | None, servos: dict[str, dict[str, Any]]) -> dict[str, Any]:
    """``config/local.yaml`` with these joints (the list replaces the built-in one, so head_tilt goes in too: v5 has no
    tilt servo, it only nods on the face). Everything else in the file is kept."""
    out = dict(local or {})
    motion = dict(out.get("motion") or {})
    motion["servos"] = {**servos, "head_tilt": dict(HEAD_TILT)}
    out["motion"] = motion
    return out


# ----------------------------------------------------------------------------- the robot
class Setup:
    def __init__(self, link: Any, ask: Callable[[str], str] = input, say: Callable[[str], None] = print,
                 sleep: Callable[[float], None] = time.sleep) -> None:
        self.link, self.ask, self.say, self.sleep = link, ask, say, sleep
        self.at: dict[int, float] = {}

    def go(self, n: int, deg: float, wait: bool = True) -> None:
        was = self.at.get(n)
        self.link.send(f"S {n} {deg:.1f} {MOVE_DPS}")
        for _ in self.link.lines(0.05):
            pass
        self.at[n] = deg
        if wait and was is not None:
            self.sleep(min(4.0, abs(deg - was) / MOVE_DPS + 0.2))

    def place(self, n: int, question: str) -> float:
        """Move servo n with the user's answers until they say this is the place."""
        self.say("")
        self.say(question)
        while True:
            angle, done = nudge(self.at[n], self.ask(f"  now at {self.at[n]:g}   + / - / ++ / -- / a number / y : "))
            if done:
                return angle
            if angle != self.at[n]:
                self.go(n, angle)

    def which(self, n: int) -> str:
        """Servo n wiggles: which part is it?"""
        self.say("")
        self.say(f"Servo {n} goes to its middle and wiggles. Keep your hands clear.")
        self.go(n, 90.0)
        self.sleep(0.8)
        while True:
            for deg in (90.0 + WIGGLE_DEG, 90.0 - WIGGLE_DEG, 90.0):
                self.go(n, deg)
            t = self.ask("  What moved?  h = the head   l = the LEFT arm   r = the RIGHT arm   "
                         "(Enter = wiggle again) : ").strip().lower()
            if t in ("q", "quit", "exit"):
                raise Quit
            if t in PARTS:
                return PARTS[t]

    def head(self, n: int) -> dict[str, Any]:
        front = self.place(n, "THE HEAD. Turn it until the face looks STRAIGHT AHEAD.")
        left = self.place(n, "Now turn the head toward the robot's LEFT arm, as far as it should ever go.\n"
                             "Stop before a cable inside the neck pulls tight.")
        self.go(n, front)
        right = self.place(n, "Now toward the robot's RIGHT arm, as far as it should ever go.")
        self.go(n, front)
        return head_joint(n, front, left, right)

    def arm(self, n: int, name: str) -> dict[str, Any]:
        rest = self.place(n, f"{SAY[name].upper()}. Move it until it hangs straight DOWN at the robot's side.")
        top = self.place(n, "Now RAISE it as high as it should ever go. Stop before it touches the head.")
        self.go(n, rest)
        return arm_joint(n, name, rest, top)

    def run(self) -> dict[str, dict[str, Any]]:
        self.say("Stand BEHIND the robot, looking at its back. Its left arm is then on your left.")
        self.say("Type q at any question to stop without saving.")
        servos: dict[str, dict[str, Any]] = {}
        for n in (0, 1, 2):
            while True:
                name = self.which(n)
                if name in servos:
                    self.say(f"  You already said servo {servos[name]['channel']} is {SAY[name]}. Look again.")
                    continue
                try:
                    servos[name] = self.head(n) if name == "head" else self.arm(n, name)
                except ValueError as e:
                    self.say(f"  That can't be right: {e}. Once more.")
                    continue
                break
        return servos

    def limp(self) -> None:
        try:
            self.link.send("OFF")
            for _ in self.link.lines(0.3):
                pass
        except Exception:  # noqa: BLE001 - already stopping
            pass


def write(path: Path, servos: dict[str, dict[str, Any]]) -> None:
    import yaml

    old = path.read_text() if path.exists() else ""
    if old:
        path.with_suffix(".yaml.bak").write_text(old)
    data = merge(yaml.safe_load(old) if old else None, servos)
    path.write_text(yaml.safe_dump(data, sort_keys=False, allow_unicode=True))


def check(servos: dict[str, dict[str, Any]]) -> list[str]:
    """The app's own checks on these joints (nothing to say when the app isn't importable: it checks at start)."""
    try:
        from littlebot.core.config import ServoChannelConfig
        from littlebot.motion.joints import JointSpec, validate_joint
    except Exception:  # noqa: BLE001
        return []
    errs: list[str] = []
    for name, entry in servos.items():
        errs += validate_joint(JointSpec.from_config(name, ServoChannelConfig(**entry)))
    return errs


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description="Teach LittleBot its head's and arms' angles (writes config/local.yaml).")
    p.add_argument("--port", default="/dev/ttyAMA0")
    p.add_argument("--config", type=Path, default=REPO_ROOT / "config" / "local.yaml")
    a = p.parse_args(argv)
    try:
        import yaml  # noqa: F401
    except ImportError:
        sys.exit("PyYAML is missing: run this with LittleBot's own Python, .venv/bin/python scripts/servo_setup.py")
    import base_test

    link = base_test.Link(a.port)
    base_test.need(link.ask("PING", "PONG"), "PING (is LittleBot stopped? systemctl --user stop littlebot)")
    setup = Setup(link)
    try:
        servos = setup.run()
    except (Quit, KeyboardInterrupt, EOFError):
        setup.limp()
        print("\nStopped. Nothing was saved.")
        return 1
    setup.limp()
    errs = check(servos)
    if errs:
        print("\nThese angles don't pass LittleBot's checks, so nothing was saved:")
        for e in errs:
            print("  " + e)
        return 1
    write(a.config, servos)
    print(f"\nSaved to {a.config}:")
    for name in ("head", "left_arm", "right_arm"):
        s = servos[name]
        print(f"  {name:9s} servo {s['channel']}: rest {s['neutral']:g}, from {s['min_angle']:g} to {s['max_angle']:g}")
    print("\nNow start LittleBot again:  systemctl --user start littlebot")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
