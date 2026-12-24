#!/usr/bin/env python3
"""Test every voice and every listening service by itself: nobody has to talk, and nothing is played.

    .venv/bin/python scripts/speech_autotest.py            # about two minutes, a few credits with each service

1. Speaking: every voice in ``assistant.tts`` says the same sentences; how soon each starts is timed.
2. Listening: ten sentences LittleBot is often asked, said by those voices in turn (half of them with room noise
   mixed in), go to every service in ``assistant.stt`` at once, at the speed of real speech. The words are known, so
   what each one heard is scored: words wrong, how soon its first words came, how soon after the last word it was done.

The services are LittleBot's own (its keys, models and settings), but the sentences only go to be written down: no
question is answered and no command is carried out. It respects the cloud switch. Don't talk to LittleBot meanwhile:
a second conversation at once can be refused by a service.

A made voice is clearer than a child across the room: this ranks the services on equal terms, not on your family's
voices. For that, leave the comparison on for a few days and use scripts/speech_report.py --judge.

The sound and the results are saved in data/speech_test/.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import statistics
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
for _p in (ROOT, ROOT / "scripts"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from speech_report import build_context, say_once  # noqa: E402
from stt_compare import _words  # noqa: E402

SENTENCES = (  # no numbers or names: services write those in different ways, all of them right
    "What is the weather like this afternoon?",
    "Make it a little louder, please.",
    "Add milk and eggs to my shopping list.",
    "Why does the moon change its shape?",
    "Tell me a short story about a sleepy dragon.",
    "Can you remind me to call grandma after dinner?",
    "Play some quiet piano music in the kitchen.",
    "What sound does a baby elephant make?",
    "Show me a picture of a volcano on the screen.",
    "Why do the leaves fall from the trees in winter?",
)
EVERY_VOICE = 5  # the first so many are said by every voice; the rest by one voice each
RATE = 16000
BLOCK = RATE * 80 // 1000
LEAD_S = 0.6  # of room before each sentence
SPEECH_RMS = 0.05
NOISE_DB = 15.0  # the noisy half: the room is this much quieter than the voice
WAIT_S = 4.0  # after the last word, a service gets this long to be done
SETTLE_S = 0.6  # ... and once all are, this long for a late rest
CLEAR_WORDS = 3  # a lead of fewer wrong words than this in the whole test is chance


# ------------------------------------------------------------------ scoring
def wrong_words(said: str, heard: str) -> int:
    """Words to change, add or take out to turn ``heard`` into ``said`` (word edit distance)."""
    a, b = _words(said).replace("'", "").split(), _words(heard).replace("'", "").split()
    row = list(range(len(b) + 1))
    for i, x in enumerate(a, 1):
        last, row[0] = row[0], i
        for j, y in enumerate(b, 1):
            last, row[j] = row[j], min(row[j] + 1, row[j - 1] + 1, last + (x != y))
    return row[-1]


@dataclass
class Result:
    said: str
    noisy: bool
    heard: str = ""
    first_ms: float | None = None  # from the first sound to its first words
    done_ms: float | None = None  # from the last sound to its final words; None: it never said it was done
    error: str = ""


@dataclass
class Ear:
    """One listening service: its stream, and what it hears in the sentence going on."""

    provider: Any
    stream: Any = None
    turns: list[tuple[float, str]] = field(default_factory=list)
    partial: str = ""
    first_at: float | None = None
    error: str = ""
    results: list[Result] = field(default_factory=list)

    @property
    def name(self) -> str:
        return str(self.provider.name)

    def on_event(self, event: Any) -> None:
        now = time.monotonic()
        if event.kind == "error":
            self.error = event.detail or "error"
        elif event.kind in ("partial", "end_of_turn") and event.text.strip():
            self.first_at = self.first_at or now
            self.partial = event.text.strip() if event.kind == "partial" else ""
            if event.kind == "end_of_turn":
                self.turns.append((now, event.text.strip()))

    async def ready(self) -> None:
        """Forget the last sentence; open the stream, again if it failed."""
        if self.error and self.stream is not None:
            with contextlib.suppress(Exception):
                await self.stream.aclose()
            self.stream = None
        self.error = ""
        try:
            if self.stream is None:
                self.stream = await self.provider.open(self.on_event)
            else:
                await self.stream.reset()
        except Exception as e:  # noqa: BLE001 - a service that can't listen is its result
            self.error = str(getattr(e, "kind", "") or type(e).__name__)
        self.turns, self.partial, self.first_at = [], "", None


# ------------------------------------------------------------------ the sound
def clip(samples: np.ndarray, rate: int, noisy: bool, seed: int) -> tuple[np.ndarray, float, float]:
    """The sentence as the microphone would give it (16 kHz, even loudness, a bit of room first), with when its
    voice starts and ends (s)."""
    from littlebot.audio.dsp import resample

    x = np.asarray(resample(np.asarray(samples, dtype=np.float32), rate, RATE), dtype=np.float32)
    loud = np.flatnonzero(np.abs(x) > 0.05 * float(np.max(np.abs(x)) or 1.0))
    x = x[loud[0]:loud[-1] + 1] if len(loud) else x
    x = x * (SPEECH_RMS / max(1e-6, float(np.sqrt(np.mean(x ** 2)))))
    lead = int(LEAD_S * RATE)
    out = np.concatenate([np.zeros(lead, dtype=np.float32), x])
    return np.clip(out + room(len(out), noisy, seed), -1.0, 1.0), lead / RATE, len(out) / RATE


def room(n: int, noisy: bool, seed: int) -> np.ndarray:
    """A room's hum: faint, or ``NOISE_DB`` below the voice."""
    x = np.random.default_rng(seed).standard_normal(n + 8).astype(np.float32)
    x = np.convolve(x, np.full(9, 1 / 9, dtype=np.float32), mode="valid")
    level = SPEECH_RMS * 10 ** (-NOISE_DB / 20) if noisy else 0.0005
    return x * (level / max(1e-9, float(np.sqrt(np.mean(x ** 2)))))


# ------------------------------------------------------------------ listening
async def listen(ears: list[Ear], said: str, sound: np.ndarray, start_s: float, end_s: float, noisy: bool,
                 seed: int) -> None:
    """The same sound to every service at once, at the speed of speech, then the quiet room until all are done."""
    await asyncio.gather(*(e.ready() for e in ears))
    tail = room(int((WAIT_S + SETTLE_S) * RATE), noisy, seed + 1000)
    audio = np.concatenate([sound, tail])
    t0 = time.monotonic()
    ends = t0 + end_s
    stop = asyncio.Event()

    async def feed(ear: Ear) -> None:
        for i in range(0, len(audio), BLOCK):
            if stop.is_set() or ear.error:
                return
            await asyncio.sleep(max(0.0, t0 + (i + BLOCK) / RATE - time.monotonic()))
            try:
                await ear.stream.feed(audio[i:i + BLOCK])
            except Exception as e:  # noqa: BLE001
                ear.error = str(getattr(e, "kind", "") or type(e).__name__)

    def done(ear: Ear) -> bool:
        return bool(ear.error) or bool(ear.turns and not ear.partial and
                                       (ear.turns[-1][0] >= ends or time.monotonic() > ends + 1.5))

    async def until_done() -> None:
        while time.monotonic() < ends + WAIT_S and not (time.monotonic() >= ends and all(done(e) for e in ears)):
            await asyncio.sleep(0.02)
        await asyncio.sleep(SETTLE_S)
        stop.set()

    await asyncio.gather(until_done(), *(feed(e) for e in ears))
    for e in ears:
        r = Result(said, noisy, " ".join([*(t for _, t in e.turns), e.partial]).strip(), error=e.error)
        if e.first_at is not None:
            r.first_ms = max(0.0, (e.first_at - t0 - start_s) * 1000)
        if e.turns and not e.partial:
            r.done_ms = max(0.0, (e.turns[-1][0] - ends) * 1000)
        e.results.append(r)


def is_noisy(i: int, voices: int) -> bool:
    """Every other sentence, and with an even number of voices not always the same ones."""
    return bool((i if voices % 2 else i + i // voices) % 2)


def usable(chain: Any, what: str) -> tuple[list[Any], list[str]]:
    """The chain's services that can be used now, and why the others can't."""
    good, bad = [], []
    for p in chain.providers if chain is not None else []:
        why = chain._why_not(p)
        good.append(p) if why is None else bad.append(f"{what} {p.name}: not tested ({why})")
    return good, bad


# ------------------------------------------------------------------ results
def _mid(values: list[float]) -> str:
    return f"{statistics.median(values):.0f}" if values else "-"


def listening_table(ears: list[Ear]) -> list[str]:
    total = sum(len(_words(s.said).split()) for s in ears[0].results) if ears else 0
    out = ["", "LISTENING (speech-to-text), best first",
           f"  {'service':12}{'words right':>12}{'wrong':>7}{'in noise':>10}{'first words, ms':>17}"
           f"{'done after, ms':>16}{'failed':>8}"]
    score = {e.name: sum(wrong_words(r.said, r.heard) for r in e.results) for e in ears}
    done = {e.name: [r.done_ms for r in e.results if r.done_ms is not None] for e in ears}
    order = sorted(ears, key=lambda e: (score[e.name], statistics.median(done[e.name] or [1e9])))
    for e in order:
        noise = sum(wrong_words(r.said, r.heard) for r in e.results if r.noisy)
        right = max(0.0, 100 * (1 - score[e.name] / max(1, total)))
        out.append(f"  {e.name:12}{right:>10.0f} %{score[e.name]:7}{noise:10}"
                   f"{_mid([r.first_ms for r in e.results if r.first_ms is not None]):>17}"
                   f"{_mid(done[e.name]):>16}{sum(bool(r.error) for r in e.results):8}")
    out += [f"  ({total} words in all; 'in noise': the wrong ones in the noisy half; 'done after': from the last "
            "sound to its final words)"]
    for e in order:
        for r in e.results:
            if r.error or wrong_words(r.said, r.heard):
                out.append(f"  {e.name} {'(noise) ' if r.noisy else ''}heard {r.heard!r} for {r.said!r}"
                           + (f" [{r.error}]" if r.error else ""))
    if len(order) > 1:
        a, b = order[0].name, order[1].name
        clear = score[b] - score[a] >= CLEAR_WORDS
        out.append(f"  Most accurate: {a}" if clear else
                   f"  Most accurate: too close to call between {a} and {b} ({score[a]} and {score[b]} words wrong)")
        timed = sorted((n for n in done if done[n]), key=lambda n: statistics.median(done[n]))
        if timed:
            out.append(f"  Quickest to finish: {timed[0]}")
    return out


def speaking_table(times: dict[str, list[dict[str, Any]]]) -> list[str]:
    good = {n: [r["first_ms"] for r in rs if "error" not in r] for n, rs in times.items()}
    order = sorted(times, key=lambda n: statistics.median(good[n] or [1e9]))
    out = ["", "SPEAKING (voices), quickest first",
           f"  {'voice':12}{'first sound, ms':>17}{'slowest, ms':>13}{'said':>6}{'failed':>8}"]
    for n in order:
        errors = sorted({r["error"] for r in times[n] if "error" in r})
        out.append(f"  {n:12}{_mid(good[n]):>17}{_mid([max(good[n])] if good[n] else []):>13}{len(good[n]):6}"
                   f"{len(times[n]) - len(good[n]):8}" + (f"  ({', '.join(errors)})" if errors else ""))
    return [*out, "  Which one sounds best only you can say: the files are <sentence>-<voice>.wav."]


# ------------------------------------------------------------------ the test
async def run(tts: Any, stt: Any, out: Path, sentences: tuple[str, ...] = SENTENCES) -> list[str]:
    from littlebot.audio.dsp import write_wav

    voices, no_voice = usable(tts, "voice")
    if any(getattr(v, "is_cloud", True) for v in voices):  # the robot's own voice only when there is no other
        voices = [v for v in voices if getattr(v, "is_cloud", True)]
    listeners, no_ear = usable(stt, "listening")
    lines = no_voice + no_ear
    if not voices:
        return [*lines, "No voice can be used now: nothing to test with."]
    print(f"1/2 Speaking: {', '.join(v.name for v in voices)}", flush=True)
    for v in voices:  # connections open first, as on the robot
        with contextlib.suppress(Exception):
            await asyncio.wait_for(v.warm(), 5.0)
    times: dict[str, list[dict[str, Any]]] = {v.name: [] for v in voices}
    clips: list[tuple[str, np.ndarray, bool]] = []
    for i, text in enumerate(sentences):
        turn = voices[i % len(voices):] + voices[:i % len(voices)]
        chosen: np.ndarray | None = None
        for v in turn:
            if i >= EVERY_VOICE and chosen is not None:
                break
            r = await say_once(tts, v, text)
            if "samples" in r:
                samples = r.pop("samples")
                write_wav(out / f"{i + 1:02d}-{v.name}.wav", samples, tts.sample_rate)
                chosen = samples if chosen is None else chosen
            times[v.name].append(r)
        if chosen is not None:
            clips.append((text, chosen, is_noisy(i, len(voices))))
    ears = [Ear(p) for p in listeners]
    if ears and clips:
        print(f"2/2 Listening: {', '.join(e.name for e in ears)}, {len(clips)} sentences at the speed of speech",
              flush=True)
        try:
            for i, (text, samples, noisy) in enumerate(clips):
                sound, start, end = clip(samples, tts.sample_rate, noisy, i)
                await listen(ears, text, sound, start, end, noisy, i)
                print(f"    {i + 1}/{len(clips)}", flush=True)
        finally:
            for e in ears:
                if e.stream is not None:
                    with contextlib.suppress(Exception):
                        await e.stream.aclose()
        lines += listening_table(ears)
    else:
        lines.append("No listening service can be used now.")
    return lines + speaking_table(times)


async def main_async(mode: str, out: Path) -> int:
    from littlebot.assistant.stt import build_stt
    from littlebot.assistant.tts import build_tts_chain

    ctx = build_context(mode)
    tts, stt = build_tts_chain(ctx), build_stt(ctx)
    try:
        lines = await run(tts, stt, out)
    finally:
        await tts.aclose()
        if stt is not None:
            await stt.aclose()
    print("\n".join(lines))
    out.mkdir(parents=True, exist_ok=True)
    (out / "results.txt").write_text(f"{time.strftime('%Y-%m-%d %H:%M')}\n" + "\n".join(lines) + "\n", encoding="utf-8")
    print(f"\nSaved in {out}")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--mode", default="pi", help="LittleBot's mode (default: pi)")
    return asyncio.run(main_async(ap.parse_args().mode, ROOT / "data" / "speech_test"))


if __name__ == "__main__":
    sys.exit(main())
