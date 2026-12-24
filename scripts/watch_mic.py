#!/usr/bin/env python3
"""Watch whether PipeWire's echo canceller passes your voice through (scripts/setup_echo_cancel.sh).

Every few seconds it records the same 2 s three ways at once with ``pw-record``: the USB microphone
itself, the echo-cancelled microphone LittleBot listens to (``littlebot_ec_mic``) and what the
echo-cancelled speaker plays (``littlebot_ec_speaker``). It prints a line when someone was loud at
the USB microphone, LittleBot wasn't playing anything, and yet the echo-cancelled microphone was
nearly silent: the canceller muted them, and to LittleBot the microphone looks dead. The recordings
go to a temporary folder and are deleted at once; only the loudness numbers are printed.

    python3 scripts/watch_mic.py                                    # until Ctrl-C
    nohup python3 scripts/watch_mic.py >> ~/mic_watch.log 2>&1 &    # in the background (stop: pkill -f watch_mic.py)
    python3 scripts/watch_mic.py --all                              # a line for every check, not only problems

Each line has the loudest sample (of 32767) at the USB microphone, the echo-cancelled one and the speaker,
then the microphones' average loudness and how many of the USB microphone's samples sat at full scale. That
tells what a noise is: a quiet room has a peak of a few hundred and an average well under 100; a click or a
knock has a high peak but a small average; something steady next to the microphone (a servo holding or
moving, a fan) has a large average; many samples at full scale mean the microphone is overdriven. The first
line also says the USB microphone's volume in PipeWire when ``wpctl`` can tell (above 1.00 is a boost).

Is it the servos? Run it with ``--all`` for a minute with the motors not armed, then armed (dashboard,
Camera & drive) with nobody talking, and compare the averages.

Standard library only (no venv needed). Needs PipeWire's pw-record and pw-cli.
"""

from __future__ import annotations

import argparse
import array
import contextlib
import math
import shutil
import subprocess
import sys
import tempfile
import time
import wave
from pathlib import Path
from typing import NamedTuple

EC_MIC = "littlebot_ec_mic"
EC_SPEAKER = "littlebot_ec_speaker"
USB_MIC_HINT = "alsa_input.usb"
FULL_SCALE = 32767  # a 16-bit sample can't be louder (32768 on the negative side): reaching it is clipping
LOUD = 2000  # peak (of 32767) at the USB microphone: someone talking near it
MUTED_SHARE = 0.1  # the echo-cancelled microphone below this share of the USB microphone's peak: muted
SPEAKER_QUIET = 500  # the speaker's peak below this: LittleBot wasn't playing (so it isn't its own echo)


def muted(ec: int, raw: int, speaker: int) -> bool:
    """The canceller muted someone: loud at the USB microphone, nearly silent after it, nothing playing."""
    return raw >= LOUD and ec < raw * MUTED_SHARE and speaker < SPEAKER_QUIET


class Levels(NamedTuple):
    """One recording: its loudest sample, its average loudness (RMS) and how many samples sit at full scale.

    The peak alone can't tell a click from a steady noise: one knock on the case reads 32768 like two seconds
    of clipping do. A quiet room has a small average (well under 100); a steady hum or whine next to the
    microphone has a large one; many samples at full scale mean the microphone itself is overdriven."""

    peak: int = 0
    average: int = 0
    full_scale: int = 0


def levels(path: Path) -> Levels:
    """The levels of a 16-bit WAV (all 0 for a missing, empty or broken one)."""
    try:
        with wave.open(str(path)) as w:
            a = array.array("h", w.readframes(w.getnframes()))
    except (OSError, wave.Error, EOFError):
        return Levels()
    if not a:
        return Levels()
    return Levels(max(map(abs, a)), int(math.sqrt(sum(x * x for x in a) / len(a))),
                  sum(1 for x in a if x >= FULL_SCALE or x <= -FULL_SCALE))


def peak(path: Path) -> int:
    """The loudest sample of a 16-bit WAV (0 for a missing, empty or broken one)."""
    return levels(path).peak


def _nodes() -> str:
    try:
        return subprocess.run(["pw-cli", "ls", "Node"], capture_output=True, text=True, timeout=5, check=False).stdout
    except (OSError, subprocess.SubprocessError):
        return ""


def usb_mic(listing: str | None = None) -> str | None:
    """The USB microphone's PipeWire node name."""
    for line in (_nodes() if listing is None else listing).splitlines():
        if "node.name" in line and USB_MIC_HINT in line:
            return line.split("=", 1)[1].strip().strip('"')
    return None


def node_id(name: str, listing: str) -> int | None:
    """The id of the node called ``name`` in ``pw-cli ls Node``'s listing ("id 52, type ..." starts each node)."""
    current: int | None = None
    for line in listing.splitlines():
        s = line.strip()
        if s.startswith("id "):
            try:
                current = int(s[3:].split(",", 1)[0])
            except ValueError:
                current = None
        elif "node.name" in s and f'"{name}"' in s:
            return current
    return None


def capture_volume(name: str) -> str | None:
    """The microphone's volume as PipeWire has it ("1.00"; ``wpctl get-volume``), with what it means. None: unknown."""
    nid = node_id(name, _nodes())
    if nid is None or not shutil.which("wpctl"):
        return None
    try:
        out = subprocess.run(["wpctl", "get-volume", str(nid)], capture_output=True, text=True, timeout=5,
                             check=False).stdout
    except (OSError, subprocess.SubprocessError):
        return None
    parts = out.split()
    if len(parts) < 2 or parts[0] != "Volume:":
        return None
    try:
        volume = float(parts[1])
    except ValueError:
        return None
    note = "a boost above 1.00: it can clip; lower it with `wpctl set-volume %d 1.0`" % nid if volume > 1.0 \
        else "no boost"
    return f"{volume:.2f}{' MUTED' if 'MUTED' in out else ''} ({note}; wpctl get-volume {nid})"


def record(target: str, seconds: float, path: Path, *, sink: bool = False) -> subprocess.Popen[bytes]:
    cmd = ["pw-record", "--format", "s16", "--channels", "1", "--target", target]
    if sink:
        cmd += ["-P", "stream.capture.sink=true"]  # what the speaker plays, not a microphone
    return subprocess.Popen(["timeout", str(seconds), *cmd, str(path)], stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL)


def check(raw_mic: str, seconds: float) -> tuple[Levels, Levels, Levels]:
    """(the echo-cancelled microphone, the USB microphone, the speaker) over the same ``seconds``."""
    with tempfile.TemporaryDirectory(prefix="littlebot-mic-") as tmp:
        files = [Path(tmp) / f for f in ("ec.wav", "usb.wav", "speaker.wav")]
        procs = [record(EC_MIC, seconds, files[0]), record(raw_mic, seconds, files[1]),
                 record(EC_SPEAKER, seconds, files[2], sink=True)]
        for p in procs:
            p.wait(timeout=seconds + 5)
        return levels(files[0]), levels(files[1]), levels(files[2])


def line(ec: Levels, raw: Levels, spk: Levels) -> str:
    """One check's line: the peaks as before, then what tells a steady noise from a click."""
    what = "MUTED: your voice didn't get through the echo canceller" if muted(ec.peak, raw.peak, spk.peak) else "ok"
    return (f"usb mic {raw.peak:5d}  echo-cancelled {ec.peak:5d}  speaker {spk.peak:5d}  {what}"
            f"  | average: usb mic {raw.average:5d}  echo-cancelled {ec.average:5d}"
            f"  | at full scale: usb mic {raw.full_scale} samples")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--seconds", type=float, default=2.0, help="each recording (default 2)")
    ap.add_argument("--every", type=float, default=5.0, help="start a check this often (default 5 s)")
    ap.add_argument("--all", action="store_true", help="a line for every check")
    args = ap.parse_args()
    if not shutil.which("pw-record"):
        print("pw-record not found (PipeWire's tools)", file=sys.stderr)
        return 2
    raw_mic = usb_mic()
    if raw_mic is None:
        print("no USB microphone in PipeWire (pw-cli ls Node)", file=sys.stderr)
        return 2
    print(f"{time.strftime('%H:%M:%S')} watching {raw_mic} -> {EC_MIC} (a line when your voice doesn't get "
          f"through{'; every check with --all' if args.all else ''})", flush=True)
    volume = capture_volume(raw_mic)
    if volume is not None:
        print(f"{time.strftime('%H:%M:%S')} the USB microphone's volume in PipeWire: {volume}", flush=True)
    checks = problems = 0
    with contextlib.suppress(KeyboardInterrupt):
        while True:
            started = time.monotonic()
            ec, raw, spk = check(raw_mic, args.seconds)
            checks += 1
            bad = muted(ec.peak, raw.peak, spk.peak)
            problems += bad
            if bad or args.all:
                print(f"{time.strftime('%H:%M:%S')} {line(ec, raw, spk)}", flush=True)
            time.sleep(max(0.0, args.every - (time.monotonic() - started)))
    print(f"{checks} checks, {problems} muted", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
