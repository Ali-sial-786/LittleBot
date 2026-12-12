"""Where PipeWire's echo canceller really plays: the robot's USB speaker, or somewhere nobody hears it.

``scripts/setup_echo_cancel.sh`` pins the canceller's output stream (``littlebot_ec_playback``) to the USB speaker
with ``target.object``, but WirePlumber links it elsewhere when the speaker isn't there yet as PipeWire starts, and
leaves it there once it is. On the robot (2026-10-31, WirePlumber 0.5.8, after the USB plugs were swapped) it played
into the ReSpeaker Lite microphone's own headphone socket: LittleBot talked, its face moved, nothing was heard, and
every check passed.

``check()`` reads the links (``pw-link -l``) and says where the canceller plays and where it should (the speaker the
drop-in names, else the USB output that isn't the microphone's); ``ensure()`` moves it there when it is wrong: the
wrong links are removed and the right ones made with ``pw-link`` (they last until PipeWire restarts, when LittleBot
checks again). LittleBot runs ``ensure()`` when its audio starts and at every conversation.

The ReSpeaker USB profile owns its links through PipeWire modules. Both commands check
the speaker, reference and chosen capture channel without rerouting any of them.

By hand: ``.venv/bin/python -m littlebot.audio.ec_route`` (where it plays) or ``... --fix``.
"""

from __future__ import annotations

import dataclasses
import logging
import os
import re
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Callable

from littlebot.audio import respeaker

log = logging.getLogger("littlebot.audio.devices")

EC_PLAYBACK = "littlebot_ec_playback"
EC_CAPTURE = "littlebot_ec_capture"
DROP_IN = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / (
    "pipewire/pipewire.conf.d/60-littlebot-echo-cancel.conf")
TIMEOUT_S = 5.0
SOON_EVERY_S = 3.0  # ensure_soon(): at most one check this often (the audio service and a call open together)

Run = Callable[[list[str]], "str | None"]

# audio.reference_to_mic: the canceller's sound also goes to the microphone board's own sound output (nothing is
# plugged into it, so nobody hears it there). The ReSpeaker Lite's chip cancels what is played *through it*; with
# the speaker on another USB device it is given nothing to cancel. Whether a copy helps is not known: Seeed's
# pages don't say what the chip uses, and the two devices' clocks drift apart. scripts/echo_lab.py measures it.
_copy_to_mic = False


def set_copy_to_mic(on: bool) -> None:
    global _copy_to_mic
    _copy_to_mic = bool(on)


def copy_to_mic() -> bool:
    return _copy_to_mic


@dataclasses.dataclass
class Route:
    playing_on: list[str]  # the nodes the canceller's sound goes to now (node.name)
    speaker: str  # where it should go ("" when no USB speaker was found)
    mic: str = ""  # where the canceller listens
    outputs: list[str] = dataclasses.field(default_factory=list)  # the canceller's output ports
    speaker_ports: list[str] = dataclasses.field(default_factory=list)  # the speaker's input ports
    mic_out: str = ""  # the microphone board's own sound output (for the copy), "" when it has none
    mic_out_ports: list[str] = dataclasses.field(default_factory=list)
    copy: bool = False  # the copy is wanted (audio.reference_to_mic)
    hardware: respeaker.Profile | None = None
    problem: str = ""

    @property
    def ok(self) -> bool:
        if self.hardware:
            return not self.problem
        if self.speaker and self.copy and self.mic_out and self.mic_out != self.speaker:
            return sorted(self.playing_on) == sorted([self.speaker, self.mic_out])
        if self.speaker:
            return self.playing_on == [self.speaker]
        # no USB speaker: anywhere but the microphone's own socket (nobody hears that)
        return bool(self.playing_on) and not any(self.mic and device_of(n) == device_of(self.mic)
                                                 for n in self.playing_on)

    def describe(self) -> str:
        if self.hardware:
            p = self.hardware
            if self.problem:
                return f"ReSpeaker USB routing failed ({self.problem})"
            ref = f" with reference on {p.reference} (speaker delay {p.delay_ms:+d} ms)" if p.reference else ""
            return f"ReSpeaker USB capture {p.mic} {p.channel}, playing on {p.speaker}{ref}"
        now = ", ".join(self.playing_on) or "nothing"
        if self.ok:
            also = " (the second is the copy for the microphone's own chip)" if len(self.playing_on) > 1 else ""
            return f"the echo canceller plays on {now}{also}"
        if self.copy and self.speaker and not self.mic_out:
            return (f"the echo canceller plays on {now}; the copy for the microphone's chip is wanted "
                    f"(audio.reference_to_mic) but the microphone has no sound output of its own in PipeWire")
        return f"the echo canceller plays on {now}, not on the speaker {self.speaker or '(no USB speaker found)'}"


def _pw_link(args: list[str]) -> str | None:
    """``pw-link <args>``'s output, or None when it isn't there or fails."""
    exe = shutil.which("pw-link")
    if exe is None:
        return None
    try:
        res = subprocess.run([exe, *args], capture_output=True, text=True, timeout=TIMEOUT_S, check=False)
    except (OSError, subprocess.SubprocessError):
        return None
    return res.stdout if res.returncode == 0 else None


def parse_links(text: str) -> dict[str, list[str]]:
    """``pw-link -l``: each output port and the input ports it feeds."""
    links: dict[str, list[str]] = {}
    port = ""
    for line in text.splitlines():
        if not line.strip():
            continue
        if not line[0].isspace():
            port = line.strip()
            continue
        m = re.match(r"\s*\|->\s*(\S.*)$", line)
        if m and port:
            links.setdefault(port, []).append(m.group(1).strip())
    return links


def node_of(port: str) -> str:
    return port.rsplit(":", 1)[0]


def channel_of(port: str) -> str:
    return port.rsplit(":", 1)[-1].rsplit("_", 1)[-1]  # output_FL -> FL, playback_MONO -> MONO


def device_of(node: str) -> str:
    """alsa_output.usb-X-00.analog-stereo and alsa_input.usb-X-00.analog-stereo -> usb-X-00 (the same USB device)."""
    rest = node.split(".", 1)[1] if node.startswith(("alsa_output.", "alsa_input.")) else node
    return rest.rsplit(".", 1)[0]


def configured_speaker(path: Path = DROP_IN) -> str:
    """The speaker the drop-in pins the canceller's playback to (``target.object`` in ``playback.props``)."""
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return ""
    m = re.search(r"playback\.props\s*=\s*\{[^}]*?target\.object\s*=\s*\"([^\"]+)\"", text, re.S)
    return m.group(1) if m else ""


def output_problem(links: dict[str, list[str]], inputs: list[str], stream: str, sink: str) -> str:
    """Check every channel, including missing links, duplicates and stray destinations."""
    ports = [p for p in inputs if node_of(p) == sink and ":playback_" in p]
    expected = sorted((channel_of(p), p) for p in ports)
    actual = sorted((channel_of(p), to) for p, targets in links.items() if node_of(p) == stream for to in targets)
    if not expected or expected != actual:
        return f"check {stream} → {sink} ({len(actual)} links for {len(expected)} ports)"
    return ""


def _usb_route(profile: respeaker.Profile, ins: str, links: dict[str, list[str]]) -> Route:
    inputs = [p.strip() for p in ins.splitlines()]
    paths = [(EC_PLAYBACK, profile.speaker)]
    if profile.reference:
        paths += [("littlebot_ec_reference", profile.reference), ("littlebot_ec_split", "littlebot_ec_bus")]
    problem = ""
    for stream, sink in paths:
        problem = output_problem(links, inputs, stream, sink)
        if problem:
            break
    captured = [(p, to) for p, targets in links.items() for to in targets if node_of(to) == EC_CAPTURE]
    if captured != [(f"{profile.mic}:capture_{profile.channel}", f"{EC_CAPTURE}:input_{profile.channel}")]:
        problem = f"expected only {profile.channel} from {profile.mic} into {EC_CAPTURE}"
    playing = sorted({node_of(to) for p, targets in links.items() if node_of(p) == EC_PLAYBACK for to in targets})
    return Route(playing, profile.speaker, profile.mic, mic_out=profile.reference, hardware=profile, problem=problem)


def check(run: Run = _pw_link, drop_in: Path = DROP_IN) -> Route | None:
    """Where the canceller plays and where it should; None when there is no canceller (or no ``pw-link``)."""
    outs, ins, linked = run(["-o"]), run(["-i"]), run(["-l"])
    if outs is None or ins is None or linked is None:
        return None
    profile = respeaker.installed(drop_in)
    if profile:
        return _usb_route(profile, ins, parse_links(linked))
    outputs = [p.strip() for p in outs.splitlines() if node_of(p.strip()) == EC_PLAYBACK]
    if not outputs:
        return None
    links = parse_links(linked)
    playing_on = sorted({node_of(i) for p in outputs for i in links.get(p, [])})
    mic = next((node_of(p) for p, to in links.items() if any(node_of(i) == EC_CAPTURE for i in to)), "")
    sink_ports: dict[str, list[str]] = {}
    for p in (line.strip() for line in ins.splitlines()):
        if p.startswith("alsa_output.") and ":playback_" in p:
            sink_ports.setdefault(node_of(p), []).append(p)
    speaker = configured_speaker(drop_in)
    if speaker not in sink_ports:  # not named, or not plugged in: the USB output that isn't the microphone's
        usb = sorted(n for n in sink_ports if n.startswith("alsa_output.usb-"))
        apart = [n for n in usb if not mic or device_of(n) != device_of(mic)]
        speaker = (apart or ([] if mic else usb) or [""])[0]
    mic_out = next((n for n in sorted(sink_ports) if mic and device_of(n) == device_of(mic) and n != speaker), "")
    return Route(playing_on, speaker, mic, outputs, sink_ports.get(speaker, []), mic_out,
                 sink_ports.get(mic_out, []), _copy_to_mic)


def _wanted(out: str, speaker_ports: list[str]) -> list[str]:
    """The speaker's ports an output port goes to: the same channel, or a mono output to every channel."""
    by_ch = {channel_of(p): p for p in speaker_ports}
    ch = channel_of(out)
    if ch in by_ch:
        return [by_ch[ch]]
    if ch == "MONO":
        return sorted(speaker_ports)
    return [by_ch["MONO"]] if "MONO" in by_ch else []


def move(route: Route, run: Run = _pw_link) -> None:
    """Link the canceller's outputs to ``route.speaker`` only (and, with the copy, to the microphone's output)."""
    links = parse_links(run(["-l"]) or "")
    for out in route.outputs:
        want = _wanted(out, route.speaker_ports)
        if route.copy and route.mic_out_ports and route.mic_out != route.speaker:
            want = want + _wanted(out, route.mic_out_ports)
        for to in links.get(out, []):
            if to not in want:
                run(["-d", out, to])
        for to in want:
            if to not in links.get(out, []):
                run([out, to])


def ensure(run: Run = _pw_link, drop_in: Path = DROP_IN) -> Route | None:
    """Check where the canceller plays, and move it to the speaker when it plays anywhere else (logged)."""
    route = check(run, drop_in)
    if route is not None and route.hardware:
        # The combine module owns both streams across hotplug. The old copy would
        # feed the Lite a second, incorrectly timed signal and change its volume.
        if not route.ok:
            log.warning("audio: %s. Check scripts/setup_echo_cancel.sh --check", route.describe())
        else:
            log.info("audio: %s", route.describe())
        return route
    if route is not None and route.copy and not route.mic_out:
        log.warning("audio: audio.reference_to_mic is on, but the microphone has no sound output of its own in "
                    "PipeWire to send the copy to (pw-link -i lists none on its USB device)")
    if route is None or route.ok:
        if route is not None and route.copy and route.mic_out:
            _full_volume(route.mic_out)
        return route
    if not route.speaker or not route.speaker_ports:
        log.warning("audio: %s; nothing to move it to: run scripts/setup_echo_cancel.sh --check", route.describe())
        return route
    move(route, run)
    after = check(run, drop_in)
    if after is not None and after.ok:
        if after.copy and after.mic_out:
            _full_volume(after.mic_out)
            log.warning("audio: %s: now %s", route.describe(), after.describe())
        else:
            log.warning("audio: %s: moved it back to the speaker", route.describe())
        return after
    log.warning("audio: %s, and it couldn't be moved: run scripts/setup_echo_cancel.sh --check",
                (after or route).describe())
    return after or route


def _full_volume(sink: str) -> None:
    """The copy at full level and not muted (the chip should get what the speaker gets; nothing is plugged into
    that output). Best effort: without ``pactl`` it stays as it is."""
    exe = shutil.which("pactl")
    if exe is None:
        return
    for args in (["set-sink-mute", sink, "0"], ["set-sink-volume", sink, "100%"]):
        try:
            subprocess.run([exe, *args], capture_output=True, timeout=TIMEOUT_S, check=False)
        except (OSError, subprocess.SubprocessError):
            return


_soon_lock = threading.Lock()
_soon_at = -1e9


def ensure_soon() -> None:
    """``ensure()`` in the background (a few milliseconds of ``pw-link``), at most once per ``SOON_EVERY_S``."""
    global _soon_at
    with _soon_lock:
        if time.monotonic() - _soon_at < SOON_EVERY_S or shutil.which("pw-link") is None:
            return
        _soon_at = time.monotonic()

    def job() -> None:
        try:
            ensure()
        except Exception:  # noqa: BLE001 - a check that fails changes nothing
            log.debug("audio: checking the echo canceller's speaker failed", exc_info=True)

    threading.Thread(target=job, name="littlebot-ec-route", daemon=True).start()


def main(argv: list[str]) -> int:
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    route = ensure() if "--fix" in argv else check()
    if route is None:
        print("No echo canceller (littlebot_ec_playback) in PipeWire, or pw-link isn't installed.")
        return 1
    said = route.describe()
    print(said[:1].upper() + said[1:] + ".")  # not capitalize(): it lowercases the device names
    if route.hardware and not route.ok:
        print("Check the USB devices and rerun scripts/setup_echo_cancel.sh --check.")
    elif not route.ok and "--fix" not in argv:
        print("Move it to the speaker: .venv/bin/python -m littlebot.audio.ec_route --fix")
    return 0 if route.ok else 2


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
