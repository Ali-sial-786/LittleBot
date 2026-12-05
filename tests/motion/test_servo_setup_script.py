"""scripts/servo_setup.py: the guided setup that learns the head's and arms' angles (no robot: a fake base)."""

from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest
import yaml

from littlebot.core.config import MotionConfig, ServoChannelConfig
from littlebot.motion.joints import JointSpec, validate_joint

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "servo_setup.py"
spec = importlib.util.spec_from_file_location("servo_setup", SCRIPT)
setup = importlib.util.module_from_spec(spec)
spec.loader.exec_module(setup)


class FakeLink:
    def __init__(self) -> None:
        self.sent: list[str] = []

    def send(self, line: str) -> None:
        self.sent.append(line)

    def lines(self, _timeout: float):
        return iter(())


def run(answers: list[str]) -> tuple[dict, FakeLink, list[str]]:
    link, said, left = FakeLink(), [], list(answers)
    s = setup.Setup(link, ask=lambda _p: left.pop(0), say=said.append, sleep=lambda _s: None)
    out = s.run()
    assert not left, f"answers not used: {left}"
    return out, link, said


def test_nudge():
    assert setup.nudge(90, "+") == (95, False)
    assert setup.nudge(90, "--") == (75, False)
    assert setup.nudge(90, " 120 ") == (120, False)
    assert setup.nudge(175, "++") == (180, False)  # never past the servo's own range
    assert setup.nudge(90, "250") == (180, False)
    assert setup.nudge(90, "Y") == (90, True)
    assert setup.nudge(90, "what") == (90, False)  # not understood: nothing moves
    with pytest.raises(setup.Quit):
        setup.nudge(90, "q")


def test_head_turns_the_way_the_gears_make_it():
    # this head's servo angle goes DOWN toward the robot's left (the gears turn it the other way)
    j = setup.head_joint(0, 100, 30, 165)
    assert (j["neutral"], j["min_angle"], j["max_angle"], j["positive_toward"]) == (100, 30, 165, "min")
    assert setup.head_joint(0, 90, 150, 20)["positive_toward"] == "max"
    with pytest.raises(ValueError):
        setup.head_joint(0, 90, 120, 150)  # both ends on one side of straight ahead


def test_arms_rest_down_and_raise_either_way():
    left = setup.arm_joint(1, "left_arm", 165, 40)  # a mirrored servo: up is a SMALLER angle
    assert (left["neutral"], left["min_angle"], left["max_angle"], left["positive_toward"]) == (165, 40, 166, "min")
    right = setup.arm_joint(2, "right_arm", 15, 140)
    assert (right["neutral"], right["min_angle"], right["max_angle"], right["positive_toward"]) == (15, 14, 140, "max")
    edge = setup.arm_joint(1, "left_arm", 180, 60)  # resting at the very end of the servo's range
    assert edge["min_angle"] < edge["neutral"] < edge["max_angle"] <= 180
    with pytest.raises(ValueError):
        setup.arm_joint(1, "left_arm", 90, 95)  # hardly any travel: a slip, not an arm


def test_every_joint_it_writes_passes_the_apps_checks():
    for entry in (setup.head_joint(0, 100, 30, 165), setup.arm_joint(1, "left_arm", 180, 40),
                  setup.arm_joint(2, "right_arm", 0, 140)):
        name = "head"
        assert validate_joint(JointSpec.from_config(name, ServoChannelConfig(**entry))) == []
    assert setup.check({"head": setup.head_joint(0, 100, 30, 165)}) == []


def test_the_whole_walk_through_with_the_arm_wires_swapped():
    # servo 0 = head, servo 1 turns out to be the RIGHT arm, servo 2 the LEFT one
    out, link, _said = run([
        "", "h",                      # wiggle again, then: the head
        "+", "+", "y",                # straight ahead at 100
        "150", "y",                   # its left end
        "--", "30", "y",              # its right end
        "r", "20", "y", "140", "y",   # servo 1: the right arm, down at 20, up at 140
        "l", "160", "y", "45", "y",   # servo 2: the left arm, down at 160, up at 45
    ])
    assert out["head"] == {"channel": 0, "neutral": 100, "min_angle": 30, "max_angle": 150, "max_speed_dps": 120,
                           "max_accel_dps2": 400, "inverted": False, "positive_toward": "max"}
    assert (out["right_arm"]["channel"], out["right_arm"]["neutral"], out["right_arm"]["positive_toward"]) == (1, 20, "max")
    assert (out["left_arm"]["channel"], out["left_arm"]["neutral"], out["left_arm"]["positive_toward"]) == (2, 160, "min")
    assert link.sent[0] == "S 0 90.0 45"  # every servo starts at its middle, slowly from then on
    assert link.sent[-1] == "S 2 160.0 45"  # ... and is left at rest


def test_the_same_part_twice_is_asked_again():
    out, _link, said = run(["h", "y", "150", "y", "30", "y",
                            "h", "l", "160", "y", "45", "y",   # "the head" again: asked once more
                            "r", "20", "y", "140", "y"])
    assert set(out) == {"head", "left_arm", "right_arm"}
    assert any("already said" in line for line in said)


def test_q_stops_without_an_answer():
    link = FakeLink()
    s = setup.Setup(link, ask=lambda _p: "q", say=lambda _t: None, sleep=lambda _s: None)
    with pytest.raises(setup.Quit):
        s.run()
    s.limp()
    assert link.sent[-1] == "OFF"


def test_write_keeps_the_rest_of_local_yaml_and_the_app_loads_it(tmp_path):
    path = tmp_path / "local.yaml"
    path.write_text("motion:\n  physical_enabled: true\n  servo_output: rp2040\nclaude:\n  model: x\n")
    servos = {"head": setup.head_joint(0, 100, 30, 165), "left_arm": setup.arm_joint(2, "left_arm", 160, 45),
              "right_arm": setup.arm_joint(1, "right_arm", 20, 140)}
    setup.write(path, servos)
    data = yaml.safe_load(path.read_text())
    assert data["claude"] == {"model": "x"} and data["motion"]["physical_enabled"] is True
    assert (tmp_path / "local.yaml.bak").read_text().startswith("motion:")
    cfg = MotionConfig(**data["motion"])
    assert set(cfg.servos) == {"head", "left_arm", "right_arm", "head_tilt"}
    for name, entry in cfg.servos.items():
        assert validate_joint(JointSpec.from_config(name, entry)) == [], name
    assert cfg.servos["left_arm"].channel == 2 and cfg.servos["left_arm"].positive_toward == "min"
