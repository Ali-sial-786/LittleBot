#!/usr/bin/env python3
"""Try the fixes for LittleBot hearing its own voice, one by one or together, and measure each (docs/ECHO_LAB.md).

    .venv/bin/python scripts/echo_lab.py status                 # what is on now
    .venv/bin/python scripts/echo_lab.py preset copy            # one of the named combinations (see PRESETS)
    .venv/bin/python scripts/echo_lab.py set copy=on limit=1.5  # or any switches by hand
    .venv/bin/python scripts/echo_lab.py measure                # play a test voice, say how much the microphone hears
    .venv/bin/python scripts/echo_lab.py results                # every measurement so far, side by side
    .venv/bin/python scripts/echo_lab.py sweep                  # measure every sound setup in turn (about 5 minutes)

The switches (``set name=value``):

    copy=on|off          the sound also goes to the microphone board's own output, for its chip (audio.reference_to_mic)
    software_ec=on|off   PipeWire's own echo canceller (off: the chip alone; PipeWire is restarted)
    mic_gain=NN          the microphone's level in PipeWire, in percent (100: as it comes)
    limit=X              the voice's loud syllables under X times its usual loudness (assistant.voice_peak_ratio; 0: off)
    match=X              a sound that matches what the speaker played by X or more is its own (0: only measured)
    raised_pitch=on|off  a shout interrupts only at the pitch of the voice it answers (the fix of 2026-12-11)
    near=X               only a sound this loud at the microphone can interrupt (assistant.interrupt_near_level)
    interrupt=talk|words|stop_word
    voices=anyone|family only the voices on Who's who can talk over it (assistant.interrupt_voices)

``set`` and ``preset`` change config/local.yaml (through scripts/set_config.py) and PipeWire, then restart LittleBot.
``measure`` changes nothing: it plays about 20 s of a made-up voice through the echo-cancelled speaker and records
the microphone before and after echo cancelling. Run it with the room quiet and LittleBot not talking. The numbers
go to data/echo_lab.csv with the switches that were on.
"""
from __future__ import annotations

import argparse
import csv
import math
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import wave
from pathlib import Path
from typing import Any

import numpy as np

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))

DROP_IN = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / (
    "pipewire/pipewire.conf.d/60-littlebot-echo-cancel.conf")
LIB_ON, LIB_OFF = "aec/libspa-aec-webrtc", "aec/libspa-aec-null"
EC_MIC, EC_SPEAKER = "littlebot_ec_mic", "littlebot_ec_speaker"
RESULTS = REPO_ROOT / "data" / "echo_lab.csv"
REC_RATE = 16000

# name -> the config setting it is (the others are PipeWire's: software_ec, mic_gain)
CONFIG_KEYS = {
    "copy": "audio.reference_to_mic",
    "limit": "assistant.voice_peak_ratio",
    "match": "assistant.interrupt_own_match",
    "raised_pitch": "assistant.interrupt_raised_at_their_pitch",
    "near": "assistant.interrupt_near_level",
    "interrupt": "assistant.interrupt",
    "voices": "assistant.interrupt_voices",
}
ON_OFF = ("copy", "raised_pitch", "software_ec")
# The combinations worth a try, each on top of "tonight" (what main does with nothing switched).
TONIGHT = {"copy": "off", "software_ec": "on", "limit": "0", "match": "0.5", "raised_pitch": "on", "near": "0.1",
           "interrupt": "talk", "voices": "anyone"}
PRESETS: dict[str, dict[str, str]] = {
    "tonight": {},  # the fixes already made, nothing new
    "before": {"raised_pitch": "off"},  # without the last fix (a shout at any pitch interrupts)
    "copy": {"copy": "on"},  # the sound also to the microphone's chip, PipeWire's canceller still on
    "chip": {"copy": "on", "software_ec": "off"},  # the chip alone
    "limit": {"limit": "1.5"},  # the voice's loud syllables evened out
    "match": {"match": "0.7"},  # sounds that match what it played don't interrupt
    "limit+match": {"limit": "1.5", "match": "0.7"},
    "all": {"copy": "on", "limit": "1.5", "match": "0.7"},
    "family": {"voices": "family"},  # only the voices on Who's who talk over it
}


def run(cmd: list[str], timeout: float = 20.0) -> tuple[int, str]:
    try:
        res = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, check=False)
    except (OSError, subprocess.SubprocessError) as e:
        return 1, str(e)
    return res.returncode, (res.stdout or "") + (res.stderr or "")


# ---------------------------------------------------------------- the switches
def parse_pairs(pairs: list[str]) -> dict[str, str]:
    """["copy=on", "limit=1.5"] -> {"copy": "on", "limit": "1.5"}; raises ValueError with words for the person."""
    out: dict[str, str] = {}
    for pair in pairs:
        name, sep, value = pair.partition("=")
        name, value = name.strip().lower(), value.strip().lower()
        if not sep or not value:
            raise ValueError(f"'{pair}': write it as name=value, e.g. copy=on")
        if name not in CONFIG_KEYS and name not in ("software_ec", "mic_gain"):
            raise ValueError(f"'{name}' isn't a switch: {', '.join([*CONFIG_KEYS, 'software_ec', 'mic_gain'])}")
        if name in ON_OFF and value not in ("on", "off"):
            raise ValueError(f"{name} is on or off")
        if name == "interrupt" and value not in ("talk", "words", "stop_word"):
            raise ValueError("interrupt is talk, words or stop_word")
        if name == "voices" and value not in ("anyone", "family"):
            raise ValueError("voices is anyone or family")
        if name in ("limit", "match", "near", "mic_gain"):
            try:
                number = float(value.rstrip("%"))
            except ValueError:
                raise ValueError(f"{name} needs a number") from None
            if name == "mic_gain" and not 5 <= number <= 150:
                raise ValueError("mic_gain is a percentage from 5 to 150")
            value = value.rstrip("%")
        out[name] = value
    return out


def config_value(name: str, value: str) -> str:
    return {"on": "true", "off": "false"}.get(value, value) if name in ON_OFF else value


def swap_library(text: str, on: bool) -> str | None:
    """The drop-in with PipeWire's canceller on (WebRTC) or off (the "null" canceller: sound passes untouched).
    None when the file has no ``library.name`` line of ours."""
    new, n = re.subn(r"(library\.name\s*=\s*)aec/libspa-aec-(?:webrtc|null)", rf"\g<1>{LIB_ON if on else LIB_OFF}", text)
    return new if n else None


def software_ec_now(path: Path = DROP_IN) -> str:
    from littlebot.audio import respeaker

    if respeaker.installed(path):
        return "hardware"
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return "not set up"
    m = re.search(r"library\.name\s*=\s*aec/libspa-aec-(\w+)", text)
    return {"webrtc": "on", "null": "off"}.get(m.group(1), m.group(1)) if m else "not set up"


def null_library_there() -> bool:
    return any(Path(p).is_file() for p in Path("/usr/lib").glob("**/spa-0.2/aec/libspa-aec-null.so"))


def nodes() -> str:
    return run(["pw-cli", "ls", "Node"])[1]


def set_software_ec(on: bool) -> bool:
    """Switch PipeWire's canceller and restart PipeWire. False (and nothing changed) when it can't be done."""
    try:
        old = DROP_IN.read_text(encoding="utf-8")
    except OSError:
        print(f"  software_ec: no echo cancelling set up ({DROP_IN} is missing): scripts/setup_echo_cancel.sh")
        return False
    new = swap_library(old, on)
    if new is None:
        print("  software_ec: the echo canceller's file isn't the one LittleBot wrote; left alone")
        return False
    if new == old:
        return True
    if not on and not null_library_there():
        print("  software_ec: this PipeWire has no pass-through canceller (libspa-aec-null.so); left on")
        return False
    DROP_IN.write_text(new, encoding="utf-8")
    run(["systemctl", "--user", "restart", "pipewire", "pipewire-pulse", "wireplumber"], 30)
    for _ in range(20):
        time.sleep(0.5)
        if EC_MIC in nodes():
            print(f"  software_ec: {'on' if on else 'off'} (PipeWire restarted)")
            return True
    DROP_IN.write_text(old, encoding="utf-8")  # the microphone didn't come back that way: as it was
    run(["systemctl", "--user", "restart", "pipewire", "pipewire-pulse", "wireplumber"], 30)
    print("  software_ec: the echo-cancelled microphone didn't come back; put back as it was")
    return False


def raw_mic() -> str:
    """The microphone PipeWire's canceller listens to (its node name), or ""."""
    try:
        from littlebot.audio import ec_route  # noqa: PLC0415

        route = ec_route.check()
    except Exception:  # noqa: BLE001
        return ""
    return route.mic if route is not None else ""


def mic_gain_now(mic: str) -> str:
    if not mic or shutil.which("pactl") is None:
        return "?"
    m = re.search(r"(\d+)%", run(["pactl", "get-source-volume", mic])[1])
    return m.group(1) if m else "?"


def current() -> dict[str, str]:
    import set_config  # noqa: PLC0415
    from littlebot.audio import respeaker

    out: dict[str, str] = {}
    for name, key in CONFIG_KEYS.items():
        try:
            value: Any = set_config.effective(key.split("."), "pi")
        except Exception:  # noqa: BLE001 - an older LittleBot without the setting
            value = "?"
        out[name] = ("on" if value else "off") if isinstance(value, bool) else f"{value:g}" \
            if isinstance(value, float) else str(value)
    out["software_ec"] = software_ec_now()
    profile = respeaker.installed(DROP_IN)
    if profile:
        out["copy"] = "USB" if profile.reference else "direct"
        out["channel"] = profile.channel
        out["delay_ms"] = str(profile.delay_ms)
    out["mic_gain"] = mic_gain_now(raw_mic())
    return out


def setup_text(now: dict[str, str]) -> str:
    keys = ("copy", "software_ec", "channel", "delay_ms", "mic_gain", "limit", "match", "raised_pitch",
            "near", "interrupt", "voices")
    return " ".join(f"{k}={now[k]}" for k in keys if k in now)


def apply(changes: dict[str, str]) -> int:
    import set_config  # noqa: PLC0415

    if {"copy", "software_ec"} & changes.keys() and software_ec_now() == "hardware":
        print("ReSpeaker USB owns the reference. Run scripts/setup_echo_cancel.sh to return to WebRTC first.")
        return 1
    failed = 0
    for name, value in changes.items():
        if name in CONFIG_KEYS:
            failed += set_config.main([CONFIG_KEYS[name], config_value(name, value)]) != 0
    if "software_ec" in changes and not set_software_ec(changes["software_ec"] == "on"):
        failed += 1
    if "mic_gain" in changes:
        mic = raw_mic()
        if not mic or shutil.which("pactl") is None:
            print("  mic_gain: the microphone wasn't found (is echo cancelling set up, and pactl installed?)")
            failed += 1
        else:
            code, out = run(["pactl", "set-source-volume", mic, f"{changes['mic_gain']}%"])
            print(f"  mic_gain: {changes['mic_gain']}% on {mic}" if code == 0 else f"  mic_gain: failed ({out.strip()})")
            failed += code != 0
    if run(["systemctl", "--user", "is-active", "--quiet", "littlebot"])[0] == 0:
        run(["systemctl", "--user", "restart", "littlebot"], 60)
        print("LittleBot restarted. Give it half a minute.")
    else:
        print("LittleBot isn't running as a service here: start it to use the new switches.")
    print("Now: " + setup_text(current()))
    return 1 if failed else 0


# ---------------------------------------------------------------- everything in one go
# What the made-up voice can tell apart: where the sound goes and how loud the microphone is. (limit and match act
# on LittleBot's own talking, so they are judged from a conversation's log lines, not here.)
SWEEP: list[tuple[str, dict[str, str]]] = [
    ("tonight", {"mic_gain": "100"}),
    ("tonight mic 60", {"mic_gain": "60"}),
    ("copy", {"copy": "on", "mic_gain": "100"}),
    ("copy mic 60", {"copy": "on", "mic_gain": "60"}),
    ("chip alone", {"copy": "on", "software_ec": "off", "mic_gain": "100"}),
]


def sweep(seconds: float, wait: float = 30.0) -> int:
    """Each setup in SWEEP measured in turn, then everything back as it was tonight, and the table."""
    if software_ec_now() == "hardware":
        print("For the ReSpeaker USB route run scripts/respeaker_usb.py instead.")
        return 1
    print(f"{len(SWEEP)} setups, about {len(SWEEP) * (seconds + wait + 10) / 60:.0f} minutes. Keep the room quiet "
          "and don't talk to LittleBot until it says it is done.")
    for n, (label, switches) in enumerate(SWEEP, 1):
        print(f"\n=== {n} of {len(SWEEP)}: {label} ===")
        if apply({**TONIGHT, "software_ec": "on", **switches}) != 0:
            print(f"'{label}' couldn't be switched on: skipped.")
            continue
        time.sleep(wait)  # LittleBot and PipeWire settle
        if measure(seconds, label, None, 0.2) != 0:
            time.sleep(15.0)
            measure(seconds, label, None, 0.2)  # once more: it may not have been ready
    print("\n=== back to tonight's setup ===")
    apply({**TONIGHT, "software_ec": "on", "mic_gain": "100"})
    print("\nDone. Every measurement:")
    return results()


# ---------------------------------------------------------------- measuring
def test_voice(seconds: float, rate: int = 48000, level: float = 0.2, seed: int = 7) -> np.ndarray:
    """A made-up voice at about LittleBot's pitch: phrases of syllables with pauses, some syllables twice as loud
    (the ones that got past the echo canceller on the robot), float32 at ``level`` RMS overall."""
    rng = np.random.default_rng(seed)
    n = int(seconds * rate)
    t = np.arange(n) / rate
    knots = rng.uniform(215, 290, n // int(0.18 * rate) + 2)
    f = np.interp(np.arange(n), np.arange(len(knots)) * int(0.18 * rate), knots)
    ph = 2 * np.pi * np.cumsum(f) / rate
    formant = 1.0 + 0.5 * np.sin(2 * np.pi * 0.9 * t)
    x = sum((0.62 ** k) * (1 + 0.4 * np.sin(k * formant)) * np.sin((k + 1) * ph) for k in range(10))
    env = np.zeros(n)
    at = 0.3
    while at < seconds - 0.3:
        phrase_end = min(seconds - 0.2, at + rng.uniform(1.2, 2.6))
        while at < phrase_end:
            dur = rng.uniform(0.11, 0.24)
            a, b = int(at * rate), min(n, int((at + dur) * rate))
            loud = 2.0 if rng.random() < 0.2 else rng.uniform(0.6, 1.1)
            env[a:b] = loud * np.sin(np.linspace(0, np.pi, max(1, b - a))) ** 0.6
            at += dur + rng.uniform(0.01, 0.05)
        at += rng.uniform(0.35, 0.7)
    x = x * env + 0.002 * rng.standard_normal(n)
    return (x / max(1e-9, math.sqrt(float(np.mean(x * x)))) * level).clip(-0.98, 0.98).astype(np.float32)


def write_wav(path: Path, x: np.ndarray, rate: int) -> None:
    with wave.open(str(path), "wb") as w:
        w.setnchannels(x.shape[1] if x.ndim == 2 else 1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes((np.clip(x, -1, 1) * 32767).astype(np.int16).tobytes())


def read_wav(path: Path) -> tuple[np.ndarray, int]:
    with wave.open(str(path), "rb") as w:
        rate, ch, width = w.getframerate(), w.getnchannels(), w.getsampwidth()
        raw = w.readframes(w.getnframes())
    kind = {2: np.int16, 4: np.int32}.get(width, np.int16)
    x = np.frombuffer(raw, dtype=kind).astype(np.float32) / float(np.iinfo(kind).max)
    return (x.reshape(-1, ch)[:, 0] if ch > 1 else x), rate


def db(a: float, b: float) -> float:
    return 20.0 * math.log10(max(a, 1e-7) / max(b, 1e-7))


def levels(x: np.ndarray, rate: int) -> np.ndarray:
    """The RMS of every 20 ms."""
    n = int(0.02 * rate)
    m = len(x) // n
    return np.sqrt(np.mean(x[:m * n].reshape(m, n) ** 2, axis=1)) if m else np.zeros(0)


def analyse(raw: np.ndarray, ec: np.ndarray, rate: int, lead: float, seconds: float) -> dict[str, float]:
    """The numbers of one measurement: ``raw`` is the microphone as PipeWire gets it, ``ec`` after its canceller;
    the voice played from ``lead`` for ``seconds``."""
    a, b = int(lead * rate), int((lead + seconds) * rate)
    quiet_raw, quiet_ec = levels(raw[:int((lead - 0.2) * rate)], rate), levels(ec[:int((lead - 0.2) * rate)], rate)
    play_raw, play_ec = levels(raw[a:b], rate), levels(ec[a:b], rate)
    if not len(play_raw) or not len(play_ec):
        return {}
    third = max(1, len(play_ec) // 3)
    rms = lambda v: float(np.sqrt(np.mean(v ** 2))) if len(v) else 0.0  # noqa: E731
    n = min(len(play_raw), len(play_ec))
    voiced = play_raw[:n] >= np.median(play_raw[:n])  # while the voice sounds (not its pauses)

    def typical(a: int, b: int) -> float:
        """What is usually left in that stretch (the median: one loud leak doesn't count as drift)."""
        part = play_ec[a:b][voiced[a:b]]
        return float(np.median(part)) if len(part) else 0.0

    first, last = typical(0, third), typical(n - third, n)
    return {
        "room_raw": rms(quiet_raw), "room_ec": rms(quiet_ec),
        "raw_avg": rms(play_raw), "raw_peak": float(play_raw.max()),
        "raw_clipped_pct": 100.0 * float(np.mean(np.abs(raw[a:b]) >= 0.985)),
        "ec_avg": rms(play_ec), "ec_peak": float(play_ec.max()),
        "ec_clipped_pct": 100.0 * float(np.mean(np.abs(ec[a:b]) >= 0.985)),
        "cancelled_db": db(rms(play_raw), rms(play_ec)),
        "bursts": float(np.sum(play_ec >= 0.1)),  # 20 ms pieces loud enough to interrupt (near_level)
        "first_third": first, "last_third": last, "drift_db": db(last, first),
    }


def measure(seconds: float, label: str, clip: Path | None, level: float) -> int:
    for tool in ("pw-play", "pw-record"):
        if shutil.which(tool) is None:
            print(f"{tool} isn't installed (sudo apt install pipewire-bin).")
            return 1
    listed = nodes()
    if EC_MIC not in listed or EC_SPEAKER not in listed:
        print("The echo-cancelled microphone and speaker aren't there: scripts/setup_echo_cancel.sh --check")
        return 1
    mic = raw_mic()
    if not mic:
        print("The microphone behind the echo canceller wasn't found (pw-link -l).")
        return 1
    lead = 1.5
    with tempfile.TemporaryDirectory(prefix="echo_lab_") as tmp:
        d = Path(tmp)
        if clip is not None:
            voice, rate = read_wav(clip)
            seconds = len(voice) / rate
        else:
            voice, rate = test_voice(seconds, level=level), 48000
        write_wav(d / "voice.wav", voice, rate)
        recs = [subprocess.Popen(["pw-record", "--target", target, "--rate", str(REC_RATE), "--channels", "1",
                                  str(d / name)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                for target, name in ((mic, "raw.wav"), (EC_MIC, "ec.wav"))]
        print(f"Measuring for {seconds + 2.5:.0f} s: keep the room quiet...")
        t0 = time.monotonic()
        time.sleep(lead)
        started = time.monotonic() - t0
        code, out = run(["pw-play", "--target", EC_SPEAKER, str(d / "voice.wav")], seconds + 15)
        time.sleep(1.0)
        for r in recs:
            r.send_signal(signal.SIGINT)
        for r in recs:
            try:
                r.wait(5)
            except subprocess.TimeoutExpired:
                r.kill()
        if code != 0:
            print(f"The test voice couldn't be played: {out.strip()[:200]}")
            return 1
        try:
            raw, r1 = read_wav(d / "raw.wav")
            ec, r2 = read_wav(d / "ec.wav")
        except (OSError, wave.Error, EOFError) as e:
            print(f"The recordings couldn't be read ({e}).")
            return 1
    if r1 != r2:
        print("The two recordings came back at different rates.")
        return 1
    got = analyse(raw, ec, r1, started, seconds)
    if not got:
        print("The recordings are too short to measure.")
        return 1
    now = current()
    row = {"when": time.strftime("%Y-%m-%d %H:%M:%S"), "label": label, "setup": setup_text(now),
           **{k: round(v, 4) for k, v in got.items()}}
    RESULTS.parent.mkdir(parents=True, exist_ok=True)
    new = not RESULTS.is_file()
    with RESULTS.open("a", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=list(row))
        if new:
            w.writeheader()
        w.writerow(row)
    print(report(row))
    return 0


# ---------------------------------------------------------------- what is on each of the microphone's channels
def read_channels(path: Path) -> tuple[np.ndarray, int]:
    """A recording as (samples, channels) float32, and its rate."""
    with wave.open(str(path), "rb") as w:
        rate, ch, width = w.getframerate(), w.getnchannels(), w.getsampwidth()
        raw = w.readframes(w.getnframes())
    kind = {2: np.int16, 4: np.int32}.get(width, np.int16)
    x = np.frombuffer(raw, dtype=kind).astype(np.float32) / float(np.iinfo(kind).max)
    return x.reshape(-1, max(1, ch)), rate


def follows(heard: np.ndarray, played: np.ndarray, rate: int, played_rate: int, lead: float) -> tuple[float, int]:
    """How closely ``heard``'s loudness follows the played voice's (0 to 1), and how late (ms): the 20 ms levels
    of both, compared at every delay up to 1 s."""
    a = levels(heard, rate)
    b = levels(played, played_rate)
    skip = int(lead / 0.02)
    best, at = 0.0, 0
    for lag in range(0, 50):
        x = a[skip + lag: skip + lag + len(b)]
        n = min(len(x), len(b))
        if n < 50:
            break
        u, v = x[:n] - x[:n].mean(), b[:n] - b[:n].mean()
        den = float(np.sqrt(np.sum(u * u) * np.sum(v * v)))
        c = float(np.sum(u * v) / den) if den > 0 else 0.0
        if c > best:
            best, at = c, lag * 20
    return best, at


def channel_run(d: Path, name: str, mic: str, voice: Path, targets: list[str], seconds: float) -> np.ndarray | None:
    """Record the microphone's two channels while the voice plays on ``targets``; (samples, 2) at REC_RATE."""
    out = d / f"{name}.wav"
    rec = subprocess.Popen(["pw-record", "--target", mic, "--rate", str(REC_RATE), "--channels", "2", str(out)],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    time.sleep(1.5)
    plays = [subprocess.Popen(["pw-play", "--target", t, str(voice)], stdout=subprocess.DEVNULL,
                              stderr=subprocess.DEVNULL) for t in targets]
    for p in plays:
        try:
            p.wait(seconds + 15)
        except subprocess.TimeoutExpired:
            p.kill()
    time.sleep(0.8)
    rec.send_signal(signal.SIGINT)
    try:
        rec.wait(5)
    except subprocess.TimeoutExpired:
        rec.kill()
    try:
        x, _ = read_channels(out)
    except (OSError, wave.Error, EOFError):
        return None
    return x if x.shape[1] >= 2 and len(x) > REC_RATE * 3 else None


def device_facts() -> str:
    """What the microphone board says about itself (firmware version, channels, rates), for the report."""
    lines = []
    code, out = run(["lsusb", "-v", "-d", "2886:"], 10)
    for line in out.splitlines():
        t = line.strip()
        if t.startswith(("idProduct", "bcdDevice", "iProduct")):
            lines.append("  " + " ".join(t.split()))
    for stream in sorted(Path("/proc/asound").glob("card*/stream0")):
        try:
            text = stream.read_text(errors="replace")
        except OSError:
            continue
        if "ReSpeaker" in text or "Seeed" in text:
            keep = [ln.strip() for ln in text.splitlines()
                    if ln.strip().startswith(("Playback", "Capture", "Format", "Channels", "Rates"))]
            lines.append("  " + " | ".join(keep))
    return "\n".join(lines) or "  (the board didn't answer lsusb)"


def channels(seconds: float) -> int:
    """Three short recordings of the microphone's two channels, to see what the chip puts on each and whether it
    uses what is played to it: the voice on the speaker only; on the speaker and to the chip; to the chip only."""
    for tool in ("pw-play", "pw-record"):
        if shutil.which(tool) is None:
            print(f"{tool} isn't installed (sudo apt install pipewire-bin).")
            return 1
    try:
        from littlebot.audio import ec_route  # noqa: PLC0415

        route = ec_route.check()
    except Exception:  # noqa: BLE001
        route = None
    if route is None or not route.mic:
        print("The microphone behind the echo canceller wasn't found: scripts/setup_echo_cancel.sh --check")
        return 1
    if route.hardware or route.mic_out in route.playing_on:
        print("A reference is already connected. Use scripts/respeaker_usb.py for a controlled USB comparison.")
        return 1
    mic, chip = route.mic, route.mic_out
    print("The microphone board:")
    print(device_facts())
    print(f"  microphone in PipeWire: {mic}")
    print(f"  its own sound output  : {chip or '(none in PipeWire)'}")
    if chip and shutil.which("pactl"):
        run(["pactl", "set-sink-volume", chip, "100%"])
        run(["pactl", "set-sink-mute", chip, "0"])
    runs = [("speaker only", [EC_SPEAKER])]
    if chip:
        runs += [("speaker + to the chip", [EC_SPEAKER, chip]), ("to the chip only (speaker silent)", [chip])]
    lead = 1.5
    got: dict[str, list[tuple[float, float, float, int]]] = {}
    with tempfile.TemporaryDirectory(prefix="echo_lab_") as tmp:
        d = Path(tmp)
        voice = test_voice(seconds)
        write_wav(d / "voice.wav", voice, 48000)
        print(f"\n{len(runs)} recordings of {seconds + 3:.0f} s. Keep the room as quiet as you can...")
        for n, (name, targets) in enumerate(runs):
            x = channel_run(d, f"run{n}", mic, d / "voice.wav", targets, seconds)
            if x is None:
                print(f"'{name}' couldn't be recorded in two channels.")
                continue
            rows = []
            for ch in range(2):
                y = x[:, ch]
                room = float(np.sqrt(np.mean(y[:int((lead - 0.3) * REC_RATE)] ** 2)))
                play = y[int(lead * REC_RATE): int((lead + seconds) * REC_RATE)]
                c, lag = follows(y, voice, REC_RATE, 48000, lead - 0.2)
                rows.append((room, float(np.sqrt(np.mean(play ** 2))) if len(play) else 0.0, c, lag))
            got[name] = rows
    if not got:
        return 1
    print(f"\n{'played on':34} {'channel':8} {'room':>6} {'voice':>6} {'follows':>8} {'late ms':>8}")
    for name, rows in got.items():
        for ch, (room, play, c, lag) in enumerate(rows):
            print(f"{name:34} {ch:<8} {room:6.3f} {play:6.3f} {c:8.2f} {lag:8d}")
    same = lambda a, b: abs(db(a, b)) < 1.0  # noqa: E731
    first = got.get("speaker only")
    both, only = got.get("speaker + to the chip"), got.get("to the chip only (speaker silent)")
    print()
    if first and same(first[0][1], first[1][1]) and abs(first[0][2] - first[1][2]) < 0.03:
        print("The two channels carry the same sound.")
    elif first:
        print(f"The two channels differ: channel 1 is {db(first[1][1], first[0][1]):+.1f} dB against channel 0 "
              "with the voice on the speaker.")
    if only:
        for ch, (room, play, c, _lag) in enumerate(only):
            if play > max(3 * room, 0.01) and c > 0.6:
                print(f"With the speaker silent, channel {ch} still carries the voice ({play:.3f}): what is played "
                      "to the chip comes straight back on that channel. It is not only a microphone.")
            else:
                print(f"With the speaker silent, channel {ch} stays quiet ({play:.3f}): nothing comes straight back.")
    if first and both:
        for ch in range(2):
            change = db(both[ch][1], first[ch][1])
            says = ("the chip takes its own voice out when it is given the sound" if change <= -6 else
                    "the sound given to the chip is added to this channel" if change >= 3 else
                    "giving the chip the sound changes little")
            print(f"Channel {ch}: {change:+.1f} dB with the sound also given to the chip: {says}.")
    return 0


# ---------------------------------------------------------------- asking the chip itself (read only)
# On the board's other firmware (I2S) the chip answers over I2C which stage of its processing each channel carries
# (resource 0xF1; command 0x30: channel 0, 0x40: channel 1; value 0 raw microphone, 1 + echo cancelling, 2 + its
# second-microphone cleaning, 3 + noise suppression, 4 + automatic gain: the factory setting, as reported by an
# owner on github.com/respeaker/ReSpeaker_Lite/issues/9). XMOS's own designs take the same commands as USB vendor
# requests (wValue: the command, with 0x80 to read; wIndex: the resource). Whether Seeed's USB firmware does is
# written nowhere: this only ASKS (a request the chip doesn't know is refused, nothing is changed).
TAPS = {0: "the raw microphone", 1: "after echo cancelling", 2: "after echo cancelling and the second-microphone "
        "cleaning", 3: "after those and noise suppression", 4: "after those, noise suppression and automatic gain"}
USB_DEVICES = Path("/sys/bus/usb/devices")


def usb_read(fd: int, command: int) -> bytes | None:
    """XMOS device-recipient vendor read. USB requests the payload byte alone (unlike I2C)."""
    import ctypes  # noqa: PLC0415
    import fcntl  # noqa: PLC0415

    class Transfer(ctypes.Structure):
        _fields_ = [("bRequestType", ctypes.c_uint8), ("bRequest", ctypes.c_uint8), ("wValue", ctypes.c_uint16),
                    ("wIndex", ctypes.c_uint16), ("wLength", ctypes.c_uint16), ("timeout", ctypes.c_uint32),
                    ("data", ctypes.c_void_p)]

    # _IOWR('U', 0, struct usbdevfs_ctrltransfer) on both 32- and 64-bit Pi OS.
    control = 0xC0005500 | (ctypes.sizeof(Transfer) << 16)
    buf = ctypes.create_string_buffer(1)
    t = Transfer(0xC0, 0, command | 0x80, 0xF1, 1, 500, ctypes.cast(buf, ctypes.c_void_p))
    try:
        got = fcntl.ioctl(fd, control, t)
    except OSError:
        return None
    return buf.raw if got == 1 else None


def chip() -> int:
    """Ask the microphone's chip, over USB, which stage of its processing each channel carries. Read only."""
    boards = []
    for d in sorted(USB_DEVICES.glob("*")):
        try:
            if ((d / "idVendor").read_text().strip() == "2886"
                    and (d / "idProduct").read_text().strip() == "0019"
                    and "respeaker lite" in (d / "product").read_text().lower()):
                boards.append(d)
        except OSError:
            continue
    if len(boards) != 1:
        print(f"Expected one USB ReSpeaker Lite (2886:0019), found {len(boards)}. No requests sent.")
        return 1
    found = boards[0]
    read = lambda name: (found / name).read_text().strip() if (found / name).is_file() else "?"  # noqa: E731
    print(f"The board: {read('product')} (product {read('idProduct')}, firmware {read('bcdDevice')})")
    faces = []
    for i in sorted(found.glob(f"{found.name}:*")):
        try:
            faces.append(f"{(i / 'bInterfaceNumber').read_text().strip()}:class "
                         f"{(i / 'bInterfaceClass').read_text().strip()}")
        except OSError:
            continue
    print("Its USB interfaces: " + ", ".join(faces) + "  (class 01 sound, fe firmware update, ff its maker's own)")
    node = f"/dev/bus/usb/{int(read('busnum')):03d}/{int(read('devnum')):03d}"
    try:
        fd = os.open(node, os.O_RDWR)
    except PermissionError:
        print("Asking the chip needs sudo: put 'sudo' before '.venv/bin/python' and run it again.")
        return 1
    except OSError as e:
        print(f"The board couldn't be opened ({e}).")
        return 1
    answered = False
    try:
        for ch, command in ((0, 0x30), (1, 0x40)):
            got = usb_read(fd, command)
            if not got:
                print(f"Channel {ch}: the chip didn't answer.")
                continue
            answered = True
            print(f"Channel {ch} returned {got.hex()}. Possible I2S meaning is {TAPS.get(got[0], 'unknown')}.")
    finally:
        os.close(fd)
    if not answered:
        print("\nNo USB answer. This does not establish whether acoustic echo cancellation works.")
    else:
        print("\nSeeed documents this control for I2S only. A reply cannot establish USB write support.")
    return 0


def report(row: dict[str, Any]) -> str:
    g = lambda k: float(row.get(k) or 0.0)  # noqa: E731
    lines = [
        f"Switches: {row.get('setup', '')}",
        f"The microphone as PipeWire gets it : average {g('raw_avg'):.3f}, loudest {g('raw_peak'):.3f}, "
        f"clipped {g('raw_clipped_pct'):.2f} % (room: {g('room_raw'):.3f})",
        f"After PipeWire's echo canceller    : average {g('ec_avg'):.3f}, loudest {g('ec_peak'):.3f}, "
        f"clipped {g('ec_clipped_pct'):.2f} % (room: {g('room_ec'):.3f})",
        f"Taken out by PipeWire's canceller  : {g('cancelled_db'):.1f} dB",
        f"Moments loud enough to interrupt   : {g('bursts'):.0f} (20 ms pieces at 0.1 or more)",
        f"End against the start (drift)      : {g('drift_db'):+.1f} dB",
        "",
        "What LittleBot hears is the second line: lower is better, and 0 moments is the aim.",
        "Clipping on the first line means the microphone itself is overloaded: try mic_gain lower.",
    ]
    if "software_ec=hardware" in row.get("setup", ""):
        # Both captures have already passed through the same USB board.
        return "\n".join([lines[0], f"LittleBot microphone average {g('ec_avg'):.3f}, peak {g('ec_peak'):.3f}",
                          lines[4], "The two recordings cannot measure onboard cancellation. "
                          "Use scripts/respeaker_usb.py --verify for a duplex test."])
    return "\n".join(lines)


def results() -> int:
    if not RESULTS.is_file():
        print("No measurements yet: scripts/echo_lab.py measure")
        return 0
    with RESULTS.open(encoding="utf-8") as f:
        rows = list(csv.DictReader(f))
    print(f"{'when':<20}{'heard avg':>10}{'loudest':>9}{'moments':>9}{'raw clip%':>10}{'drift dB':>9}  switches")
    for r in rows:
        g = lambda k: float(r.get(k) or 0.0)  # noqa: E731, B023
        print(f"{r.get('when', ''):<20}{g('ec_avg'):>10.3f}{g('ec_peak'):>9.3f}{g('bursts'):>9.0f}"
              f"{g('raw_clipped_pct'):>10.2f}{g('drift_db'):>+9.1f}  {r.get('label') or ''} {r.get('setup', '')}")
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("status", help="what is on now")
    p = sub.add_parser("set", help="change switches: name=value ...")
    p.add_argument("pairs", nargs="+")
    p = sub.add_parser("preset", help="a named combination: " + ", ".join(PRESETS))
    p.add_argument("name", choices=sorted(PRESETS))
    p = sub.add_parser("measure", help="play a test voice and measure what the microphone hears")
    p.add_argument("--seconds", type=float, default=20.0)
    p.add_argument("--label", default="")
    p.add_argument("--clip", type=Path, default=None, help="a WAV to play instead of the made-up voice")
    p.add_argument("--level", type=float, default=0.2, help="how loud the made-up voice is (RMS, default 0.2)")
    sub.add_parser("results", help="every measurement so far")
    p = sub.add_parser("channels", help="what the microphone board puts on each of its two channels")
    p.add_argument("--seconds", type=float, default=12.0)
    sub.add_parser("chip", help="ask the microphone's chip which processing each channel carries (read only; sudo)")
    p = sub.add_parser("sweep", help="measure every sound setup in turn, then go back to tonight's")
    p.add_argument("--seconds", type=float, default=20.0)
    args = ap.parse_args(argv)
    if args.cmd == "status":
        print("Now: " + setup_text(current()))
        if software_ec_now() == "hardware":
            print("ReSpeaker USB routing is installed. Run scripts/respeaker_usb.py --verify to test it.")
            return 0
        print("Presets: " + "; ".join(f"{k} ({setup_text({**TONIGHT, **v})})" if k in ("tonight",) else
                                     f"{k} (+ {' '.join(f'{a}={b}' for a, b in v.items())})" for k, v in PRESETS.items()))
        return 0
    if args.cmd == "set":
        try:
            changes = parse_pairs(args.pairs)
        except ValueError as e:
            print(e)
            return 2
        return apply(changes)
    if args.cmd == "preset":
        return apply({**TONIGHT, **PRESETS[args.name]})
    if args.cmd == "channels":
        return channels(max(6.0, min(30.0, args.seconds)))
    if args.cmd == "chip":
        return chip()
    if args.cmd == "sweep":
        return sweep(max(5.0, min(60.0, args.seconds)))
    if args.cmd == "measure":
        return measure(max(5.0, min(120.0, args.seconds)), args.label, args.clip, max(0.02, min(0.5, args.level)))
    return results()


if __name__ == "__main__":
    raise SystemExit(main())
