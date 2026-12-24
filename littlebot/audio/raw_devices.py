"""The microphone and the speaker themselves, without anything in between that changes the sound.

LittleBot's own ears (littlebot/audio/ears/) take the echo out of the microphone. They need the microphone as it is:
PipeWire's echo canceller (scripts/setup_echo_cancel.sh) also takes away parts of what people say while LittleBot
talks, and what is gone can't be heard any more. Its devices are the desktop's default once it is set up, so
:class:`RawDevices` goes past them:

* with PipeWire (Raspberry Pi OS): the USB microphone and the USB speaker are found among PipeWire's own devices,
  and two ALSA names that lead straight to them (:data:`RAW_MIC`, :data:`RAW_SPEAKER`) are written to a small
  private ALSA file that only the sound process reads. Going through PipeWire, a video in the browser and
  LittleBot can both use the speaker, and everything the speaker plays can be listened to as well
  (:data:`RAW_MONITOR`, opened within :func:`of_the_speaker`).
* without it: the USB devices directly, as PortAudio lists them.

Nothing is installed and no file of the user's is changed; echo cancelling in PipeWire may stay set up for other
programs.
"""

from __future__ import annotations

import contextlib
import json
import logging
import os
import re
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Any, Iterator

from littlebot.audio import devices as dev

log = logging.getLogger("littlebot.audio.duplex")

RAW_MIC = "littlebot_raw_mic"
RAW_SPEAKER = "littlebot_raw_speaker"
RAW_MONITOR = "littlebot_raw_monitor"  # what the speaker plays, whichever program plays it
_DUMP_TIMEOUT_S = 5.0
_SYSTEM_CONF = "/usr/share/alsa/alsa.conf"
_PLUGIN = "libasound_module_pcm_pipewire.so"
_AUTO = ("", "auto", "default", "none", dev.EC_MIC, dev.EC_SPEAKER)


# ---------------------------------------------------------------------------------------------- PipeWire's devices
def pipewire_nodes(dump: str) -> list[dict[str, str]]:
    """The microphones and speakers in ``pw-dump``'s JSON: ``{id, name, kind ("input"/"output"), card, text, label}``."""
    out = []
    for obj, props in _objects(dump, "Node"):
        name, cls = str(props.get("node.name", "")), str(props.get("media.class", ""))
        kind = {"Audio/Source": "input", "Audio/Sink": "output"}.get(cls)
        if kind is None or name.startswith("littlebot_ec"):
            continue
        card = props.get("device.id")
        text = " ".join(str(props.get(k, "")) for k in ("node.name", "node.description", "node.nick",
                                                        "alsa.card_name", "api.alsa.card.name"))
        out.append({"id": str(obj.get("id")), "name": name, "kind": kind, "text": text.lower(),
                    "label": str(props.get("node.description") or props.get("node.nick") or name),
                    "card": str(card) if card is not None else re.sub(r"^alsa_(in|out)put\.|\.[^.]*$", "", name)})
    return out


def _objects(dump: str, what: str) -> list[tuple[dict[str, Any], dict[str, Any]]]:
    """The objects of this kind in ``pw-dump``'s JSON, each with its properties."""
    try:
        data = json.loads(dump)
    except ValueError:
        return []
    these = [o for o in data if isinstance(o, dict) and o.get("type") == f"PipeWire:Interface:{what}"] \
        if isinstance(data, list) else []
    return [(o, (o.get("info") or {}).get("props") or {}) for o in these]


def recorded_by(dump: str, pid: int) -> set[str]:
    """The ids of the devices a process is recording from right now (of a speaker: what it plays)."""
    clients = {str(o.get("id")) for o, props in _objects(dump, "Client")
               if str(pid) in (str(props.get("pipewire.sec.pid")), str(props.get("application.process.id")))}
    streams = {o.get("id") for o, props in _objects(dump, "Node")
               if props.get("media.class") == "Stream/Input/Audio" and str(props.get("client.id")) in clients}
    links = [o.get("info") or {} for o, _ in _objects(dump, "Link")]
    return {str(link.get("output-node-id")) for link in links if link.get("input-node-id") in streams}


def _wanted(spec: Any) -> str | None:
    """What the setting asks for, as words to look for in a device's description; None: no wish; "system"."""
    if spec is None or isinstance(spec, (bool, int)):
        return None
    text = str(spec).strip().lower()
    if text in _AUTO or text.lstrip("-").isdigit():
        return None
    # PortAudio's names look like "UACDemoV1.0: USB Audio (hw:2,0)": the card's own name is the first part
    return re.split(r":\s|\s*\(hw:", text)[0].strip() or None


def choose_nodes(nodes: list[dict[str, str]], mic: Any, speaker: Any) -> tuple[dict[str, str] | None, ...]:
    """The (microphone, speaker) among PipeWire's devices to use (None: the desktop's default one). As
    scripts/setup_echo_cancel.sh: the USB ones, on two different cards when there is a choice, because a USB
    speaker often has a (useless) microphone of its own, and a USB microphone a headphone output."""
    def candidates(kind: str, spec: Any) -> list[dict[str, str]]:
        these = [n for n in nodes if n["kind"] == kind]
        want = _wanted(spec)
        if want == "system":
            return []
        if want:
            return [n for n in these if want in n["text"]]
        return [n for n in these if ".usb-" in n["name"]]

    mics, speakers = candidates("input", mic), candidates("output", speaker)

    def pick(these: list[dict[str, str]], other: dict[str, str] | None) -> dict[str, str] | None:
        apart = [n for n in these if other is None or n["card"] != other["card"]] or these
        return apart[0] if apart else None

    if len(speakers) <= 1 or len(mics) > 1:
        s = pick(speakers, None)
        m = pick(mics, s)
    else:
        m = pick(mics, None)
        s = pick(speakers, m)
    return m, s


def alsa_text(mic: str | None, speaker: str | None, system: str = _SYSTEM_CONF) -> str:
    """An ALSA configuration: the system's, plus the two names."""
    def pcm(name: str, which: str, node: str | None) -> str:
        target = f'    {which}_node "{node}"\n' if node else ""
        return f"pcm.{name} {{\n    type pipewire\n{target}}}\n"

    return (f"<{system}>\n{pcm(RAW_MIC, 'capture', mic)}{pcm(RAW_SPEAKER, 'playback', speaker)}"
            f"{pcm(RAW_MONITOR, 'capture', speaker)}")


@contextlib.contextmanager
def of_the_speaker() -> Iterator[None]:
    """A stream opened in here records what a speaker plays instead of a microphone (:data:`RAW_MONITOR`)."""
    before = os.environ.get("PIPEWIRE_ALSA")
    os.environ["PIPEWIRE_ALSA"] = "{ stream.capture.sink = true }"  # read by PipeWire's ALSA plugin when it opens
    try:
        yield
    finally:
        if before is None:
            del os.environ["PIPEWIRE_ALSA"]
        else:
            os.environ["PIPEWIRE_ALSA"] = before


def _plugin_present() -> bool:
    return any(next(Path(d).glob(f"*/alsa-lib/{_PLUGIN}"), None) or (Path(d) / "alsa-lib" / _PLUGIN).exists()
               for d in ("/usr/lib", "/usr/lib64", "/usr/local/lib") if Path(d).is_dir())


def _dump() -> str | None:
    if shutil.which("pw-dump") is None:
        return None
    try:
        done = subprocess.run(["pw-dump"], capture_output=True, text=True,  # noqa: S603, S607
                              timeout=_DUMP_TIMEOUT_S, check=False)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return done.stdout if done.returncode == 0 and done.stdout.strip() else None


class RawDevices:
    """Finds the two devices for a process that does nothing else: it changes which ALSA configuration the process
    reads and starts PortAudio again when the devices changed."""

    def __init__(self) -> None:
        self._text = ""  # of our private ALSA file
        self._path: Path | None = None
        self._pair: tuple[dict[str, Any], dict[str, Any]] | None = None  # as PortAudio lists them now
        self.monitor: dict[str, Any] | None = None  # what the speaker plays (after find(); None: not possible here)
        self._asked: tuple[str, str] | None = None

    def find(self, mic: Any, speaker: Any) -> tuple[dict[str, Any], dict[str, Any]]:
        """The microphone and speaker to open, as PortAudio devices with a "label" for people. Raises
        AudioDeviceError when there are none."""
        dev.set_echo_cancel("off")
        labels = self._through_pipewire(mic, speaker)
        if labels is not None and self._pair is not None:
            return self._pair  # the same devices as last time: nothing to look for
        self._pair = self.monitor = None
        dev.refresh_portaudio()  # reads the ALSA configuration again, and finds devices plugged in since
        if labels is not None:
            devs = dev.query_devices()
            m = next((d for d in devs if d["name"] == RAW_MIC and d["max_input_channels"] > 0), None)
            s = next((d for d in devs if d["name"] == RAW_SPEAKER and d["max_output_channels"] > 0), None)
            if m is not None and s is not None:
                self._pair = {**m, "label": labels[0]}, {**s, "label": labels[1]}
                self.monitor = next((d for d in devs if d["name"] == RAW_MONITOR and d["max_input_channels"] > 0), None)
                return self._pair
            log.info("sound: PortAudio doesn't list PipeWire's devices: using its own list")
        return dev.find_device(_own(mic), "input"), dev.find_device(_own(speaker), "output")

    @property
    def around_monitor(self) -> contextlib.AbstractContextManager[None]:
        """What to open :attr:`monitor` in."""
        return of_the_speaker()

    def forget(self) -> None:
        """Opening them failed: look again from the start next time."""
        self._pair = self.monitor = None

    def astray(self, mic: Any, speaker: Any) -> bool:
        """Whether this process records from other devices than it should, though both are there. When one is unplugged
        PipeWire moves whoever used it to the default device, and doesn't move them back when it is there again."""
        dump = _dump() or "" if self._path is not None else ""
        now = recorded_by(dump, os.getpid())
        should = choose_nodes(pipewire_nodes(dump), mic, speaker)
        return bool(now) and None not in should and not {n["id"] for n in should if n} <= now

    def close(self) -> None:
        """Remove the private ALSA file."""
        path, self._path, self._text = self._path, None, ""
        if path is not None:
            path.unlink(missing_ok=True)

    def _through_pipewire(self, mic: Any, speaker: Any) -> tuple[str, str] | None:
        """Make RAW_MIC and RAW_SPEAKER lead to the devices themselves; what they are called. None: no PipeWire
        here, or not possible."""
        if not _plugin_present():
            return None
        nodes = pipewire_nodes(_dump() or "")
        if not {"input", "output"} <= {n["kind"] for n in nodes}:
            return None
        m, s = choose_nodes(nodes, mic, speaker)
        if (m is None and _wanted(mic) is None) or (s is None and _wanted(speaker) is None):
            return None  # no USB microphone or speaker there: let PortAudio's own list decide
        text = alsa_text(m["name"] if m else None, s["name"] if s else None,
                         os.environ.get("LITTLEBOT_ALSA_CONF") or _SYSTEM_CONF)
        if text != self._text:
            self._pair = self.monitor = None
            if not self._write(text):
                return None
        return m["label"] if m else "the default microphone", s["label"] if s else "the default speaker"

    def _write(self, text: str) -> bool:
        """Write the private ALSA file (in memory where possible) and make ALSA in this process read it."""
        home = os.environ.get("XDG_RUNTIME_DIR") or tempfile.gettempdir()
        path = Path(home) / f"littlebot-alsa-{os.getpid()}.conf"
        try:
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, "O_NOFOLLOW", 0), 0o600)
            with os.fdopen(fd, "w") as f:
                f.write(text)
        except OSError as e:
            log.info("sound: no private ALSA file (%s)", e)
            return False
        self._text, self._path = text, path
        os.environ["ALSA_CONFIG_PATH"] = str(path)
        return True


def _own(spec: Any) -> Any:
    """The setting for PortAudio's own list: PipeWire's echo-cancelled devices mean "find one"."""
    return None if str(spec).strip().lower() in (dev.EC_MIC, dev.EC_SPEAKER) else spec
