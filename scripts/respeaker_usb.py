#!/usr/bin/env python3
"""Calibrate the ReSpeaker Lite with a separate USB speaker on the Pi.

    .venv/bin/python scripts/respeaker_usb.py          # measure only
    .venv/bin/python scripts/respeaker_usb.py --probe  # short USB signal check
    .venv/bin/python scripts/respeaker_usb.py --apply  # install a verified setting
    .venv/bin/python scripts/respeaker_usb.py --verify # test the installed route while you talk

Leave both speaker outputs on the Lite empty. Two runs play synthetic speech.
Keep the room quiet. Temporary recordings are discarded. See docs/ECHO_LAB.md.
"""
from __future__ import annotations

import argparse
import contextlib
import dataclasses
import json
import os
import signal
import subprocess
import sys
import tempfile
import time
import wave
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from littlebot.audio import dsp, ec_route, respeaker  # noqa: E402
from littlebot.audio.errors import TTSError  # noqa: E402
from littlebot.audio.tts.espeak import EspeakTTS  # noqa: E402
from scripts.echo_lab import (  # noqa: E402
    EC_MIC, EC_SPEAKER, REC_RATE, db, device_facts, follows, levels, read_channels, test_voice, write_wav,
)

# Extra delay after PipeWire's reported latency compensation. Positive sends the
# reference first. Test both directions because the two USB devices buffer independently.
DELAYS = (0, 10, 20, 35, 50, 70, -10, -25)
MIN_REDUCTION_DB = 10.0
# The monitors are digital copies recorded as signed 16-bit PCM. Their gain
# can differ from both the acoustic speaker level and each other.
MONITOR_FLOOR = 2 / 32768
RATE = REC_RATE
PREFIX = f"littlebot_probe_{os.getpid()}"
PHRASE = 2 * RATE


def speech(seconds: int, *, confirm: bool = False) -> np.ndarray:
    """Use LittleBot's offline voice. Short equal-level phrases let us replay identical controls."""
    words = (("A cat sits by the door.", "The little train rolls by.", "Rain falls on the window.",
              "A red balloon goes up.", "We can see the mountains.") if confirm else
             ("The sun is shining today.", "A boat floats on the river.", "Birds sing in the garden."))
    voice = EspeakTTS(pitch=48 if confirm else 65, base_wpm=185)
    parts = []
    for i, line in enumerate(words[:seconds // 2]):
        try:
            samples, rate = voice.synthesize(line)
            samples = dsp.resample(samples, rate, RATE)
            active = np.flatnonzero(np.abs(samples) > 0.005)
            if not len(active):
                raise TTSError("No speech")
            samples = samples[active[0]:active[-1] + 1]
            # Leave space for delay offsets and avoid cutting a word at a block boundary.
            pad = RATE // 10
            if len(samples) > PHRASE - 2 * pad:
                samples = np.interp(np.linspace(0, len(samples) - 1, PHRASE - 2 * pad),
                                    np.arange(len(samples)), samples)
            clip = np.zeros(PHRASE, dtype=np.float32)
            clip[pad:pad + len(samples)] = samples
        except TTSError:
            if i == 0:
                print("Local speech unavailable. Using synthetic syllables.")
            clip = test_voice(2, rate=RATE, level=0.12, seed=(19 if confirm else 7) + i)
        parts.append(np.clip(clip * (0.12 / max(rms(clip), 1e-6)), -0.96, 0.96))
    return np.concatenate(parts)


def signals(voice: np.ndarray, delays: tuple[int, ...]) -> tuple[np.ndarray, dict[str | int, slice]]:
    """Train on real paired playback first. Keep the reference gaps below XMOS's 3 s mode switch."""
    quiet = np.zeros(3 * RATE // 5, dtype=np.float32)
    blocks = [np.column_stack((quiet, quiet))]
    windows = {}
    start = len(quiet)
    # The Lite's USB build can estimate delay at startup. An isolated reference
    # would give the estimator no acoustic echo to lock onto, so play it last.
    for key in ("warmup", "speaker", *delays, "repeat", "reference"):
        if key == "warmup":
            audio = voice[:2 * PHRASE]
        elif isinstance(key, int):
            audio = voice
        else:
            audio = voice[-PHRASE:]
        block = np.zeros((len(audio) + RATE * 80 // 1000, 2), dtype=np.float32)
        delay = delays[0] if key == "warmup" else key
        offset = int(delay * RATE / 1000) if isinstance(delay, int) else 0
        left, right = max(0, offset), max(0, -offset)
        if key != "reference":
            block[left:left + len(audio), 0] = audio
        if key != "speaker" and key != "repeat":
            block[right:right + len(audio), 1] = audio
        blocks.append(block)
        windows[key] = slice(start, start + len(audio))
        start += len(block)
    return np.concatenate(blocks), windows


def rms(x: np.ndarray) -> float:
    return float(np.sqrt(np.mean(np.square(x))))


def aligned(recording: np.ndarray, expected: np.ndarray, name: str) -> np.ndarray:
    """Locate playback in each independently started recording."""
    score, lag = follows(recording, expected, RATE, RATE, 0)
    if score < 0.45:
        raise ValueError(f"{name} does not follow playback (match {score:.2f}, RMS {rms(recording):.6f}). "
                         "Check mute, volume and the USB links.")
    start = lag * RATE // 1000
    return recording[start:]


def pattern_match(want: np.ndarray, got: np.ndarray) -> float:
    """Compare 20 ms envelopes with up to 60 ms of recorder drift, within the 80 ms guard."""
    # Use all samples for the separate RMS check. This tolerance applies only
    # to the monitor pattern, never to the audio sent to the hardware or mic.
    score = 0.0
    for shift in (0, 1, -1, 2, -2, 3, -3):
        a = want[max(0, shift):len(want) + min(0, shift)]
        b = got[max(0, -shift):len(got) - max(0, shift)]
        if np.ptp(a) and np.ptp(b):
            score = max(score, float(np.corrcoef(a, b)[0, 1]))
    return score


def check_monitor(recording: np.ndarray, expected: np.ndarray, windows: dict, name: str,
                  *, skip_bad_delays: bool = False) -> set[int]:
    """Validate each block against this output's own solo control. Never skip a control."""
    x = aligned(recording, expected, name)
    if len(x) < len(expected):
        raise ValueError(f"Short {name} monitor recording.")
    # A single dropout or burst must not bias the expected gain for the rest of the run.
    control = next((key for key in ("speaker", "reference", "alone")
                    if key in windows and rms(expected[windows[key]]) > 0), None)
    if control is None:
        raise ValueError(f"No active control for {name}.")
    baseline = rms(x[windows[control]])
    gain = baseline / rms(expected[windows[control]])
    print(f"{name} monitor baseline {baseline:.6f} RMS, "
          f"recording lead {(len(recording) - len(x)) * 1000 // RATE} ms.")
    if baseline < MONITOR_FLOOR:
        raise ValueError(f"{name} {control} control too quiet to measure. Check the output and its monitor volume.")
    rejected = set()
    for key, window in windows.items():
        want, got = levels(expected[window], RATE), levels(x[window], RATE)
        target, actual = gain * rms(want), rms(got)
        if target == 0:
            # Also catch crossfeed on quiet monitors, down to the PCM noise floor.
            if actual > max(MONITOR_FLOOR / 2, min(0.001, 0.02 * baseline)):
                raise ValueError(f"Unexpected audio on {name} during {key} control ({actual:.6f} RMS). "
                                 "Pause other audio and check for a stereo downmix.")
            continue
        # Check the timing of the syllables too. Unrelated audio can have the right RMS.
        match = pattern_match(want, got)
        change = db(actual, target)
        if actual >= MONITOR_FLOOR and abs(change) <= 1.5 and match >= 0.85:
            continue
        label = f"{key:+d} ms" if isinstance(key, int) else f"{key} control"
        detail = (f"{name} at {label} measured {actual:.6f} RMS, expected {target:.6f} "
                  f"({change:+.1f} dB, pattern match {match:.2f}).")
        if not skip_bad_delays or not isinstance(key, int):
            raise ValueError(detail)
        print(f"Skipping delay. {detail}")
        rejected.add(key)
    return rejected


def check_outputs(monitors: list[np.ndarray], played: np.ndarray, windows: dict) -> dict:
    """A delay is usable only when both physical outputs played their parts."""
    if not monitors or (played.ndim == 2 and len(monitors) != 2):
        raise ValueError("Missing USB playback monitor.")
    rejected, problems = set(), []
    for i, (monitor, name) in enumerate(zip(monitors, ("USB speaker", "Lite reference"))):
        expected = played if played.ndim == 1 else played[:, i]
        try:
            rejected.update(check_monitor(monitor, expected, windows, name, skip_bad_delays=True))
        except ValueError as exc:
            problems.append(str(exc))
    if problems:
        raise ValueError(" ".join(problems))
    if rejected and all(key in rejected for key in windows if isinstance(key, int)):
        raise ValueError("No timing passed both output checks. Pause other audio and check USB volume and routing.")
    return {key: window for key, window in windows.items() if key not in rejected}


@dataclasses.dataclass(frozen=True)
class Result:
    channel: str
    delay: int
    reduction: float
    peak: float
    bursts: int

    @property
    def passed(self) -> bool:
        return self.reduction >= MIN_REDUCTION_DB and not self.bursts


def analyse(mic: np.ndarray, played: np.ndarray, windows: dict, threshold: float, *, probe: bool = False) -> list[Result]:
    """Compare each physical capture channel with itself. Never compare a quiet channel with a louder one."""
    results = []
    if np.array_equal(mic[:, 0], mic[:, 1]):
        print("USB channels are identical sample for sample. Measuring FL once.")
        mic = mic[:, :1]
    phrase = played[windows["speaker"], 0]
    if len(mic) < len(played):
        raise ValueError("Short microphone recording.")
    for name, channel in zip(("FL", "FR"), mic.T):
        # Find the acoustic delay from the two unreferenced phrases, never
        # from the warm-up, which a working AEC may remove almost entirely.
        matches = [follows(channel[windows[k].start:], phrase, RATE, RATE, 0)
                   for k in ("speaker", "repeat", "reference")]
        lag = max(matches[:2] if max(matches[:2])[0] >= 0.45 else matches)[1]
        x = channel[lag * RATE // 1000:]
        if len(x) < len(played):
            print(f"{name} could not align a complete microphone recording.")
            continue
        room = rms(x[:RATE // 2])
        a, b, reference = (rms(x[windows[k]]) for k in ("speaker", "repeat", "reference"))
        print(f"{name} speaker alone {a:.4f} RMS, repeat {b:.4f}, reference alone {reference:.4f}, room {room:.4f}")
        print(f"{name} phrase matches (1 is exact)  " + "  ".join(
            f"{label} {score:.2f} at {ms} ms" for label, (score, ms) in zip(("speaker", "repeat", "Lite"), matches)))
        valid = True
        if np.max(np.abs(x)) >= 0.985:
            print(f"{name} clipped. Lower speaker volume and repeat.")
            valid = False
        baseline = min(a, b)
        if min(matches[0][0], matches[1][0]) < 0.45 or abs(matches[0][1] - matches[1][1]) > 80:
            print(f"{name} could not track both speaker-only phrases at a consistent delay.")
            valid = False
        if baseline < max(0.003, 3 * room) or abs(db(a, b)) > 4:
            print(f"{name} speaker echo too weak or unstable. Need {max(0.003, 3 * room):.4f} RMS in both controls.")
            valid = False
        if reference > max(3 * room, baseline * 0.2):
            if matches[2][0] >= 0.45:
                print(f"{name} follows the Lite-only phrase with the USB speaker silent. Check for audio loopback.")
            else:
                print(f"{name} rose during Lite-only playback without matching the phrase. Check room noise or gain.")
            valid = False
        if not valid:
            print(f"{name} controls failed. Showing microphone levels for diagnosis only.")
        for delay, window in windows.items():
            if not isinstance(delay, int):
                continue
            frames = levels(x[window], RATE)
            # Use the exact same words in every comparison. Also check the
            # full settled interval so a quiet final phrase cannot hide echo.
            tail = rms(x[window][-PHRASE:])
            settled = slice(min(window.start + PHRASE, window.stop - PHRASE), window.stop)
            residual = max(tail, rms(x[settled]) * rms(phrase) / rms(played[settled, 0]))
            peak = float(frames.max())
            bursts = int(np.sum(frames >= threshold))
            if probe or not valid:
                print(f"  {delay:+4d} ms  paired {tail:.4f} RMS  peak {peak:.4f}  bursts {bursts}")
            if not valid:
                continue
            if tail < 1e-6:
                print(f"{name} became silent at {delay:+d} ms. Cannot verify an open microphone.")
                continue
            row = Result(name, delay, db(baseline, residual), peak, bursts)
            if not probe:
                print(f"  {delay:+4d} ms  {row.reduction:5.1f} dB reduction  peak {peak:.4f}  bursts {bursts}")
            results.append(row)
    return results


@contextlib.contextmanager
def process(args: list[str], stop: int = signal.SIGTERM):
    child = subprocess.Popen(args, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        yield child
    finally:
        if child.poll() is None:
            child.send_signal(stop)
        try:
            child.wait(5)
        except subprocess.TimeoutExpired:
            child.kill()
            child.wait()


def output(*args: str) -> str:
    return subprocess.check_output(args, stderr=subprocess.DEVNULL, text=True, timeout=10)


def check_mutes(graph: list[dict], profile: respeaker.Profile) -> None:
    """A sink monitor may have its own mute and level, independent of the audible speaker."""
    names = {profile.speaker: "USB speaker", profile.reference: "Lite reference", profile.mic: "Lite microphone"}
    for obj in graph:
        if obj.get("type") != "PipeWire:Interface:Node":
            continue
        info = obj.get("info") or {}
        node = (info.get("props") or {}).get("node.name")
        if node not in names:
            continue
        for props in (info.get("params") or {}).get("Props") or []:
            if props.get("mute") or not any(props.get("channelVolumes") or [1]):
                raise ValueError(f"{names[node]} is muted or at zero volume. Check wpctl status.")
            if node != profile.mic and (props.get("monitorMute") or not any(props.get("monitorVolumes") or [1])):
                raise ValueError(f"{names[node]} monitor is muted or at zero volume. Check the monitor input level.")


def check_bus(profile: respeaker.Profile) -> None:
    links = ec_route.parse_links(output("pw-link", "-l"))
    inputs = output("pw-link", "-i").splitlines()
    for stream, sink in (("playback", profile.speaker), ("reference", profile.reference)):
        problem = ec_route.output_problem(links, inputs, f"{PREFIX}_{stream}", sink)
        if problem:
            raise ValueError(problem)


def check_inputs(targets: list[str], links: dict[str, list[str]]) -> None:
    """Verify that the raw mic and two monitors are actually recording the requested ports."""
    for i, target in enumerate(targets):
        sources = [src for src, dests in links.items() for dest in dests
                   if ec_route.node_of(dest) == f"{PREFIX}_rec{i}"]
        port = "monitor_" if i else "capture_"
        if not sources or any(not src.startswith(f"{target}:{port}") for src in sources):
            raise ValueError(f"Expected recording from {target} {port} ports, got {sources}.")
        if not i and sorted(ec_route.channel_of(src) for src in sources) != ["FL", "FR"]:
            raise ValueError("Expected both raw Lite microphone channels.")


def report_gains(profile: respeaker.Profile, graph: list[dict]) -> None:
    """Locate attenuation along the test path without touching anyone's listening volume."""
    labels = {profile.speaker: "USB speaker", profile.reference: "Lite output", profile.mic: "Lite mic",
              f"{PREFIX}_player": "test player", f"{PREFIX}_bus": "test bus",
              f"{PREFIX}_playback": "speaker stream", f"{PREFIX}_reference": "reference stream",
              f"{PREFIX}_rec0": "mic recorder", f"{PREFIX}_rec1": "speaker tap", f"{PREFIX}_rec2": "Lite tap"}
    changes = []
    for obj in graph:
        info = obj.get("info") or {}
        node = (info.get("props") or {}).get("node.name")
        if obj.get("type") != "PipeWire:Interface:Node" or node not in labels:
            continue
        for props in (info.get("params") or {}).get("Props") or []:
            for key in ("volume", "channelVolumes", "softVolumes", "monitorVolumes"):
                values = props.get(key, [])
                if not isinstance(values, list):
                    values = [values]
                if any(abs(v - 1) > 0.001 for v in values):
                    changes.append(f"{labels[node]} {key} " + "/".join(f"{v:.5g}" for v in values))
    print("PipeWire linear gains differing from 1.0  " + (", ".join(changes) or "none reported"), flush=True)


def record(profile: respeaker.Profile, played: np.ndarray, *, live: bool = False) -> list[np.ndarray]:
    """Record both monitors and either raw USB stereo (calibration) or LittleBot's actual mic (verification)."""
    targets = [EC_MIC if live else profile.mic, profile.speaker]
    if profile.reference:
        targets.append(profile.reference)
    sink = EC_SPEAKER if live else PREFIX + "_bus"
    channels = [1 if live else 2, 1, 1]
    with tempfile.TemporaryDirectory(prefix="littlebot-usb-") as tmp:
        path = Path(tmp)
        write_wav(path / "test.wav", played, RATE)
        files = []
        with contextlib.ExitStack() as stack:
            for i, target in enumerate(targets):
                files.append(path / f"{i}.wav")
                source = "stream.capture.sink = true state.restore-props = false" if i else "stream.dont-remix = true"
                props = (f"{{ node.name = {PREFIX}_rec{i} node.dont-move = true node.dont-fallback = true "
                         f"state.restore-target = false {source} }}")
                stack.enter_context(process(["pw-record", "--target", target, "--properties", props, "--rate",
                                             str(RATE), "--format", "s16", "--channels", str(channels[i]),
                                             str(files[-1])], signal.SIGINT))
            time.sleep(0.5)
            if not live:
                check_bus(profile)
                check_inputs(targets, ec_route.parse_links(output("pw-link", "-l")))
            args = ["pw-play", "--target", sink, "--properties",
                    f"{{ node.name = {PREFIX}_player node.dont-fallback = true node.dont-move = true "
                    "state.restore-target = false stream.dont-remix = true }",
                    str(path / "test.wav")]
            with process(args) as player:
                if live:
                    time.sleep(9)
                    print("Speak now. Count from one to five.", flush=True)
                    time.sleep(6)
                    print("Repeat the same count while the test voice plays.", flush=True)
                else:
                    time.sleep(0.4)
                    report_gains(profile, json.loads(output("pw-dump")))
                if player.wait(timeout=len(played) / RATE + 10):
                    raise ValueError(f"Cannot play the test on {sink}.")
            time.sleep(0.5)
            if not live:
                check_bus(profile)
                check_inputs(targets, ec_route.parse_links(output("pw-link", "-l")))
        recordings = []
        for i, file in enumerate(files):
            samples, rate = read_channels(file)
            if rate != RATE or samples.shape[1] != channels[i] or len(samples) < len(played):
                raise ValueError(f"Wrong rate, channels or short recording for {file.name}.")
            recordings.append(samples if channels[i] == 2 else samples[:, 0])
        return recordings


def measure(profile: respeaker.Profile, voice: np.ndarray,
            delays: tuple[int, ...]) -> tuple[np.ndarray, np.ndarray, dict]:
    played, windows = signals(voice, delays)
    print(f"Keep the room quiet for {len(played) / RATE:.0f} seconds, including the final silent pause.", flush=True)
    mic, spk, ref = record(profile, played)
    print(f"USB microphone recording RMS   FL {rms(mic[:, 0]):.6f}   FR {rms(mic[:, 1]):.6f}")
    valid = check_outputs([spk, ref], played, windows)
    if not np.any(mic):
        raise ValueError("Both microphone channels are silent. Check the Lite's mute button and input level.")
    return mic, played, valid


def trial(profile: respeaker.Profile, delays: tuple[int, ...], threshold: float, *, confirm: bool = False) -> list[Result]:
    voice = speech(10 if confirm else 6, confirm=confirm)
    mic, played, windows = measure(profile, voice, delays)
    return analyse(mic, played, windows, threshold)


@contextlib.contextmanager
def calibration_bus(profile: respeaker.Profile):
    # pw-cli owns the temporary module. Closing it removes only the trial bus.
    with process(["pw-cli", "-m", "load-module", "libpipewire-module-combine-stream",
                  profile.bus_args(PREFIX)]) as bus:
        for _ in range(30):
            if bus.poll() is not None:
                raise ValueError("Cannot load PipeWire's combine-stream module.")
            try:
                check_bus(profile)
                break
            except ValueError:
                time.sleep(0.1)
        else:
            check_bus(profile)
        yield


def calibrate(profile: respeaker.Profile, threshold: float) -> Result | None:
    rows = [r for r in trial(profile, DELAYS, threshold) if r.passed]
    if not rows:
        return None
    best = max(rows, key=lambda r: (r.reduction, -r.peak, -abs(r.delay)))
    print(f"Checking {best.channel} at {best.delay:+d} ms with a different test voice.")
    again = trial(profile, (best.delay,), threshold, confirm=True)
    return next((r for r in again if r.channel == best.channel and r.delay == best.delay and r.passed), None)


def verify(threshold: float) -> int:
    """Check actual duplex audio. An energy difference is evidence of audibility, not word recognition."""
    route = ec_route.check()
    if not route or not route.hardware:
        raise ValueError("No ReSpeaker USB route detected. Run --verify only after --apply succeeds.")
    if not route.ok:
        raise ValueError(f"{route.describe()}. Run scripts/setup_echo_cancel.sh --check.")
    voice = speech(8, confirm=True)
    played = np.concatenate((np.zeros(RATE), voice, np.zeros(6 * RATE), voice, np.zeros(RATE)))
    print("Keep quiet until prompted, then count out loud twice.", flush=True)
    mic, *monitors = record(route.hardware, played, live=True)
    if route.hardware.reference and len(monitors) != 2:
        raise ValueError("Missing Lite reference monitor.")
    windows = {"alone": slice(RATE, 9 * RATE), "count": slice(10 * RATE, 15 * RATE),
               "talk": slice(15 * RATE, 23 * RATE)}
    check_outputs(monitors, played, windows)
    # All recorders start ~0.5 s before playback. Leave margins for startup and human reaction time.
    echo = levels(mic[2 * RATE:9 * RATE], RATE)
    alone = levels(mic[10 * RATE:15 * RATE], RATE)
    both = levels(mic[16 * RATE:23 * RATE], RATE)
    floor = max(0.002, 3 * rms(echo))
    print(f"Test voice alone {rms(echo):.4f} RMS, your count {rms(alone):.4f}, both {rms(both):.4f}.")
    if np.max(np.abs(mic)) >= 0.985 or echo.max() >= threshold:
        print("The mic clipped or the test voice alone could interrupt. Check volume and recalibrate.")
        return 2
    if np.sum(alone > floor) < 20 or np.sum(both > floor) < 20 or db(rms(both), rms(alone)) < -9:
        print("Could not confirm your voice stayed audible during playback. Check the mic and repeat.")
        return 2
    print("Speech levels rose in both windows. Check a real conversation for intelligibility and interruptions.")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--probe", action="store_true", help="check USB playback and microphone controls in 11 seconds")
    mode.add_argument("--apply", action="store_true", help="install only after both tests pass")
    mode.add_argument("--verify", action="store_true", help="check speech during playback on the installed route")
    parser.add_argument("--speaker", default="", help="name of the separate USB speaker, e.g. UACDemo")
    parser.add_argument("--mic", default="", help="name of the Lite if several are connected")
    args = parser.parse_args(argv)
    from littlebot.core.config import load_config

    cfg = load_config(mode="pi", use_dotenv=False)
    threshold = cfg.assistant.interrupt_near_level or 0.1
    try:
        if args.apply or args.verify:
            for device, expected in ((cfg.audio.microphone.device, EC_MIC), (cfg.audio.speaker.device, EC_SPEAKER)):
                if cfg.audio.echo_cancel == "off" or str(device).lower() not in ("none", "", "auto", "default", expected):
                    raise ValueError("Use audio.echo_cancel auto and automatic microphone and speaker devices.")
        if args.verify:
            return verify(threshold)
        graph = json.loads(output("pw-dump"))
        profile = respeaker.discover(graph, args.speaker, args.mic)
        print(f"Speaker {profile.speaker}\nReference {profile.reference}\nMicrophone {profile.mic}")
        print(device_facts())
        check_mutes(graph, profile)
        print("Both outputs on the Lite must be empty. Keep the usual speaker volume and pause other audio.")
        with calibration_bus(profile):
            if args.probe:
                mic, played, windows = measure(profile, speech(2), (0,))
                if not analyse(mic, played, windows, threshold, probe=True):
                    print("USB playback passed but the microphone comparison failed. Settings unchanged.")
                    return 2
                print("Playback and microphone controls passed. Run --apply to measure echo cancellation.")
                return 0
            print(f"Looking for at least {MIN_REDUCTION_DB:g} dB reduction with no 20 ms bursts at {threshold:g}.")
            result = calibrate(profile, threshold)
    except (OSError, EOFError, wave.Error, ValueError, subprocess.SubprocessError) as exc:
        print(f"USB test stopped. {exc} Settings unchanged.")
        return 1
    if result is None:
        print("Could not confirm useful hardware cancellation. Settings unchanged. See docs/ECHO_LAB.md.")
        return 2
    print(f"Confirmed {result.channel} at {result.delay:+d} ms, {result.reduction:.1f} dB on the second pass.")
    if not args.apply:
        print("Measurement only. Run again with --apply to install.")
        return 0
    code = subprocess.call(["bash", str(ROOT / "scripts/setup_echo_cancel.sh"), "--respeaker-usb",
                            "--mic", profile.mic, "--speaker", profile.speaker,
                            "--mic-channel", result.channel, "--delay-ms", str(result.delay)])
    if code == 0:
        print("Next, test talking over playback with .venv/bin/python scripts/respeaker_usb.py --verify")
    return code


if __name__ == "__main__":
    raise SystemExit(main())
