#!/usr/bin/env python3
"""What is the noise at LittleBot's microphone? (when it only hears a voice from close up)

Records a few seconds from the USB microphone itself (before the echo canceller) while the room is QUIET, and says
how loud the noise is, where in the sound it sits and what that usually means:

    mains hum          tones at 50 or 60 Hz and their multiples: electrical (the charger, a ground loop)
    rumble             most of it below 300 Hz, no clear tone: air blowing over the microphone (a fan) or the body
                       shaking it
    a whine            one steady tone: a fan's motor, a power converter's coil
    hiss               spread evenly over everything: a fan's rush of air, the microphone's own gain turned far
                       up, or electrical noise on its power. ``--fan-test`` tells the first from the others.

    cd ~/LittleBot && .venv/bin/python scripts/mic_noise.py            # stay silent while it records (4 s)
    .venv/bin/python scripts/mic_noise.py --seconds 8
    .venv/bin/python scripts/mic_noise.py --fan-test       # the same with the Pi's fan stopped for a few seconds

Run it again after changing ONE thing (the charger unplugged, the fan stopped, a lid off) and compare the first
line. The recording goes to a temporary folder and is deleted at once; only numbers are printed.

Needs LittleBot's own Python (numpy) and PipeWire's pw-record.
"""

from __future__ import annotations

import argparse
import glob
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import wave
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))

RATE = 16000
QUIET = 150  # average level (of 32767) of a quiet room at a healthy microphone: below this there is nothing to find
BANDS = ((0, 100, "below 100 Hz"), (100, 300, "100-300 Hz"), (300, 3400, "300-3400 Hz (voices)"),
         (3400, RATE // 2, "above 3400 Hz"))


def spectrum(x: Any, rate: int = RATE) -> tuple[Any, Any]:
    """Average power per 1 Hz bin (1 s frames, half overlapping, Hann window): (frequencies, power)."""
    import numpy as np

    x = np.asarray(x, dtype=np.float64)
    x = x - x.mean()
    n = rate
    if len(x) < n:
        x = np.pad(x, (0, n - len(x)))
    win = np.hanning(n)
    frames = [x[i:i + n] * win for i in range(0, len(x) - n + 1, n // 2)]
    power = np.mean([np.abs(np.fft.rfft(f)) ** 2 for f in frames], axis=0)
    return np.fft.rfftfreq(n, 1.0 / rate), power


def band_shares(freqs: Any, power: Any) -> list[tuple[str, float]]:
    total = float(power.sum()) or 1.0
    return [(name, float(power[(freqs >= lo) & (freqs < hi)].sum()) / total) for lo, hi, name in BANDS]


def tones(freqs: Any, power: Any, count: int = 5) -> list[tuple[int, float]]:
    """The clearest steady tones: (Hz, share of all the sound within 2 Hz of it), strongest first. A tone stands at
    least 12 times above the sound around it."""
    import numpy as np

    total = float(power.sum()) or 1.0
    out: list[tuple[int, float]] = []
    p = power.copy()
    for _ in range(count * 4):
        i = int(np.argmax(p))
        if i < 20:  # below 20 Hz: not sound
            p[max(0, i - 2):i + 3] = 0.0
            continue
        around = np.concatenate([power[max(0, i - 40):max(0, i - 4)], power[i + 5:i + 41]])
        floor = float(np.median(around)) if len(around) else 0.0
        share = float(power[max(0, i - 2):i + 3].sum()) / total
        if floor > 0 and power[i] >= 12.0 * floor and share >= 0.01:
            out.append((int(round(float(freqs[i]))), share))
        p[max(0, i - 4):i + 5] = 0.0
        if len(out) >= count or p.max() <= 0:
            break
    return out


def mains_share(freqs: Any, power: Any) -> tuple[int, float]:
    """(50 or 60, the share of all the sound that sits on that frequency's first ten multiples)."""
    total = float(power.sum()) or 1.0
    best = (50, 0.0)
    for base in (50, 60):
        got = 0.0
        for k in range(1, 11):
            f = base * k
            got += float(power[(freqs >= f - 1.5) & (freqs <= f + 1.5)].sum())
        if got / total > best[1]:
            best = (base, got / total)
    return best


def steadiness(x: Any, rate: int = RATE) -> float:
    """The quietest quarter second's loudness as a share of the loudest's: near 1 = a machine, low = it comes and
    goes (voices, a room)."""
    import numpy as np

    x = np.asarray(x, dtype=np.float64)
    n = rate // 4
    chunks = [np.sqrt(np.mean(x[i:i + n] ** 2)) for i in range(0, len(x) - n + 1, n)]
    if not chunks or max(chunks) <= 0:
        return 1.0
    return float(min(chunks) / max(chunks))


def verdict(average: float, shares: list[tuple[str, float]], found: list[tuple[int, float]],
            mains: tuple[int, float], steady: float) -> str:
    if average < QUIET:
        return "quiet: nothing here that would stop it hearing you"
    low = shares[0][1] + shares[1][1]
    if mains[1] >= 0.4:
        return (f"mains hum ({mains[0]} Hz and its multiples carry {mains[1]:.0%} of it): electrical. Try it with "
                "the charger unplugged; if it stays, a ground loop between the Pi and the servo power")
    top = found[0] if found else None
    if top is not None and top[1] >= 0.3:
        what = "a low hum" if top[0] < 300 else "a whine"
        return (f"{what}: one tone at {top[0]} Hz carries {top[1]:.0%} of it: a motor (the fan) or a power "
                "converter's coil, by sound or through the wiring")
    if low >= 0.6:
        how = "steady" if steady >= 0.5 else "coming and going"
        return (f"rumble ({low:.0%} below 300 Hz, {how}): air blowing over the microphone (a fan) or the body "
                "shaking it. Try it with the fan stopped or the lid off")
    if steady >= 0.5:
        return ("hiss (spread over everything, steady): a fan's rush of air (--fan-test tells), the microphone's own "
                "gain turned far up, or electrical noise on its power")
    return "it comes and goes and has no one pitch: sounds in the room (voices, a TV), not a fault"


def analyse(channels: list[Any], rate: int = RATE) -> dict[str, Any]:
    """Everything this prints, from the recorded channels (numbers only)."""
    import numpy as np

    per = [float(np.mean(np.abs(np.asarray(c, dtype=np.float64)))) for c in channels]
    loud = channels[int(np.argmax(per))]
    freqs, power = spectrum(loud, rate)
    shares = band_shares(freqs, power)
    found = tones(freqs, power)
    mains = mains_share(freqs, power)
    steady = steadiness(loud, rate)
    return {"average": per, "peak": [int(np.max(np.abs(c))) if len(c) else 0 for c in channels], "bands": shares,
            "tones": found, "mains": mains, "steady": steady,
            "verdict": verdict(max(per) if per else 0.0, shares, found, mains, steady)}


def render(a: dict[str, Any]) -> str:
    out = ["level (of 32767; a quiet room is under %d):  " % QUIET + "   ".join(
        f"microphone {i + 1}: average {avg:.0f}, peak {pk}" for i, (avg, pk) in enumerate(zip(a["average"], a["peak"])))]
    out.append("where the sound is:  " + "   ".join(f"{name} {share:.0%}" for name, share in a["bands"]))
    out.append("clear tones:  " + (", ".join(f"{hz} Hz ({share:.0%})" for hz, share in a["tones"]) or "none"))
    out.append(f"on {a['mains'][0]} Hz and its multiples: {a['mains'][1]:.0%}   steady: {a['steady']:.0%} "
               "(100 % = a machine, low = it comes and goes)")
    out.append("looks like:  " + a["verdict"])
    return "\n".join(out)


def read_wav(path: Path) -> list[Any]:
    import numpy as np

    with wave.open(str(path)) as w:
        n, ch = w.getnframes(), w.getnchannels()
        data = np.frombuffer(w.readframes(n), dtype="<i2")
    if ch > 1:
        data = data[:len(data) - len(data) % ch].reshape(-1, ch)
        return [data[:, i] for i in range(ch)]
    return [data]


def listen(mic: str, seconds: float) -> dict[str, Any] | None:
    """Record ``seconds`` from the USB microphone and look at it (None: the recording failed)."""
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "noise.wav"
        proc = subprocess.Popen(["pw-record", "--format", "s16", "--rate", str(RATE), "--channels", "2", "--target",
                                 mic, str(path)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            proc.wait(timeout=max(1.0, seconds))
        except subprocess.TimeoutExpired:
            proc.terminate()
            proc.wait(timeout=3)
        try:
            channels = read_wav(path)
        except (OSError, wave.Error, EOFError):
            return None
    if not channels or len(channels[0]) < RATE // 2:
        return None
    return analyse(channels)


# ----------------------------------------------------------------------------- the Pi's fan
FAN_RPM = "/sys/devices/platform/cooling_fan/hwmon/hwmon*/fan1_input"
FAN_OFF = ("FAN_PWM", "op", "dh")  # Pi 5: the fan's control line held high = stopped
FAN_AUTO = ("FAN_PWM", "a0")  # ... back to the Pi's own control


def fan_rpm() -> int | None:
    for path in glob.glob(FAN_RPM):
        try:
            return int(Path(path).read_text().strip())
        except (OSError, ValueError):
            continue
    return None


def pinctrl(args: tuple[str, ...]) -> bool:
    """Run pinctrl (as it is, else through sudo without asking). False when neither worked."""
    for cmd in (["pinctrl", *args], ["sudo", "-n", "pinctrl", *args]):
        try:
            if subprocess.run(cmd, capture_output=True, timeout=5, check=False).returncode == 0:
                return True
        except (OSError, subprocess.SubprocessError):
            continue
    return False


def compare(before: dict[str, Any], after: dict[str, Any]) -> str:
    """What stopping the fan did to the noise, in one line."""
    a, b = max(before["average"]), max(after["average"])
    if a < QUIET:
        return "it was quiet already: nothing to compare"
    drop = 1.0 - b / a
    if drop >= 0.5:
        return (f"the fan: the noise fell by {drop:.0%} with it stopped (average {a:.0f} -> {b:.0f}). The microphone "
                "hears the fan")
    if drop >= 0.2:
        return (f"partly the fan: the noise fell by {drop:.0%} with it stopped (average {a:.0f} -> {b:.0f}); the rest "
                "has another cause")
    return (f"not the fan: stopping it changed the noise by {drop:+.0%} only (average {a:.0f} -> {b:.0f}). It is "
            "electrical, or the microphone itself")


def fan_test(mic: str, seconds: float) -> int:
    rpm = fan_rpm()
    if rpm is None:
        print("no fan found on this Pi (no cooling_fan in /sys): the noise is not a fan the Pi drives")
        return 1
    print(f"fan running: {rpm} rpm. Stay silent for about {2 * seconds + 6:.0f} s…", flush=True)
    before = listen(mic, seconds)

    def stop(_sig: int, _frame: Any) -> None:  # the terminal went away: the fan still gets switched back on
        raise KeyboardInterrupt

    for sig in (signal.SIGHUP, signal.SIGTERM):
        signal.signal(sig, stop)
    after = None
    try:
        if not pinctrl(FAN_OFF):
            print("couldn't stop the fan (pinctrl refused, and sudo would ask for a password). Run this once and try "
                  "again:  sudo -v")
            return 1
        time.sleep(3.0)  # it spins down
        stopped = fan_rpm()
        after = listen(mic, seconds)
    finally:
        back = pinctrl(FAN_AUTO)
    print(f"fan stopped: {stopped} rpm, then switched back on: {'yes' if back else 'NO (run: sudo pinctrl FAN_PWM a0)'}")
    if before is None or after is None:
        print("a recording came out empty")
        return 1
    print("\nWITH THE FAN RUNNING\n" + render(before))
    print("\nWITH THE FAN STOPPED\n" + render(after))
    print("\nso:  " + compare(before, after))
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="What is the noise at LittleBot's microphone? (stay silent while it "
                                             "records)")
    ap.add_argument("--seconds", type=float, default=4.0)
    ap.add_argument("--wav", type=Path, help="look at this recording instead of making one")
    ap.add_argument("--fan-test", action="store_true", help="measure, stop the Pi's fan for a few seconds, measure "
                                                            "again, switch it back on")
    a = ap.parse_args(argv)
    try:
        import numpy  # noqa: F401
    except ImportError:
        print("numpy is missing: run this with LittleBot's own Python, .venv/bin/python scripts/mic_noise.py")
        return 2
    if a.wav is not None:
        print(render(analyse(read_wav(a.wav))))
        return 0
    import watch_mic

    if not shutil.which("pw-record"):
        print("pw-record not found (PipeWire's tools)", file=sys.stderr)
        return 2
    mic = watch_mic.usb_mic()
    if mic is None:
        print("no USB microphone found in PipeWire", file=sys.stderr)
        return 2
    if a.fan_test:
        return fan_test(mic, a.seconds)
    print(f"recording {a.seconds:g} s from {mic}: stay silent…", flush=True)
    result = listen(mic, a.seconds)
    if result is None:
        print("the recording came out empty or too short (is the microphone in use by something that locks it?)")
        return 1
    print(render(result))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
