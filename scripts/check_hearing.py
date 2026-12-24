#!/usr/bin/env python3
"""Does LittleBot hear you while it talks? A test of about a minute, with the robot's own microphone and speaker.

    systemctl --user stop littlebot                    # the microphone and speaker have to be free
    .venv/bin/python scripts/check_hearing.py          # follow what it says
    .venv/bin/python scripts/check_hearing.py --volume 0.6 --tries 5
    systemctl --user start littlebot

LittleBot talks for a moment, then you talk over it a few times. It says how much of its own voice its ears take out of
the microphone, whether it stopped for you, how quickly, and what would help. Nothing is recorded. With LittleBot
running, the same test is on its dashboard (Audio & devices). Exit status: 0 when it hears you well, 1 when it
doesn't always, 2 when the test couldn't be done.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import sqlite3
import sys
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
for folder in (REPO_ROOT, REPO_ROOT / "scripts"):
    if str(folder) not in sys.path:
        sys.path.insert(0, str(folder))

VERDICTS = {"good": "It hears you well while it talks.", "fair": "It hears you, but not every time.",
            "poor": "It has trouble hearing you.", "failed": "The test didn't work."}


def setting(data_path: Path, key: str, default: Any) -> Any:
    """What a parent chose on the dashboard (read only)."""
    try:
        with sqlite3.connect(f"file:{data_path / 'littlebot.db'}?mode=ro", uri=True) as db:
            row = db.execute("SELECT value FROM kv WHERE key = ?", (f"setting:{key}",)).fetchone()
        return json.loads(row[0]) if row else default
    except (sqlite3.Error, ValueError, OSError):
        return default


def running() -> list[int]:
    from diagnose import find_littlebot_pids  # noqa: PLC0415 - scripts/diagnose.py

    return find_littlebot_pids()


async def test(cfg: Any, args: argparse.Namespace) -> Any:
    from littlebot.audio.duplex_process import DuplexProcess  # noqa: PLC0415
    from littlebot.audio.hearing_test import HearingTest, test_voice  # noqa: PLC0415
    from littlebot.audio.voice_lines import VoiceLineStore, default_folder  # noqa: PLC0415

    a, data = cfg.audio, Path(cfg.data_path)
    volume = args.volume if args.volume is not None else float(setting(data, "audio.volume", a.speaker.volume))
    voice, who = test_voice(VoiceLineStore(default_folder(data)))
    sound = DuplexProcess(on_piece=lambda p: None, on_event=lambda what, info: None)
    print(f"  LittleBot's voice in this test: {who}, volume {min(volume, a.speaker.max_volume):.0%}\n")
    try:
        return await HearingTest(
            sound, mic=a.microphone.device, speaker=a.speaker.device, voice=voice, who=who, tries=args.tries,
            volume=min(volume, a.speaker.max_volume), max_pitch_hz=cfg.chatgpt.live_barge_in_max_pitch_hz,
            mic_gain=float(setting(data, "audio.input_gain", a.microphone.input_gain) or 1.0),
            say=lambda step, text: print(f"  {'>>' if step == 'talk' else '  '} {text}", flush=True)).run()
    finally:
        await asyncio.to_thread(sound.quit)


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0], epilog="\n".join(__doc__.split("\n")[2:]),
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--volume", type=float, help="another volume than the robot's own (0..1)")
    p.add_argument("--tries", type=int, default=3, help="how often you talk over it (default 3)")
    p.add_argument("--json", action="store_true", help="print the result as JSON as well")
    p.add_argument("--verbose", action="store_true", help="show LittleBot's own log lines about the sound")
    args = p.parse_args(argv)
    logging.basicConfig(level=logging.INFO if args.verbose else logging.ERROR, format="  %(message)s")
    print("LittleBot hearing test\n")
    if running():
        print("  LittleBot is running and has the microphone. Stop it first (systemctl --user stop littlebot), or use the\n"
              "  same test on its dashboard: Audio & devices.")
        return 2
    from littlebot.audio.hearing_test import in_the_way  # noqa: PLC0415
    from littlebot.core.config import load_config  # noqa: PLC0415

    cfg = load_config(mode="pi")
    try:
        result = asyncio.run(test(cfg, args))
    except KeyboardInterrupt:
        print("\n  Stopped.")
        return 2
    result.settings = in_the_way(cfg)
    verdict, found, tips = result.summary()
    print(f"\n{VERDICTS[verdict]}")
    for line in found:
        print(f"  - {line}")
    if tips:
        print("What could help:")
        for line in tips:
            print(f"  - {line}")
    if args.json:
        print(json.dumps(result.as_dict(), indent=2))
    return {"good": 0, "failed": 2}.get(verdict, 1)


if __name__ == "__main__":
    raise SystemExit(main())
