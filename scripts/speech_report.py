#!/usr/bin/env python3
"""Which speech-to-text and which voice did best, from what LittleBot was already asked.

    .venv/bin/python scripts/speech_report.py              # what the logs say (sends nothing anywhere)
    .venv/bin/python scripts/speech_report.py --judge 30   # you pick who heard right, names hidden (sends nothing)
    .venv/bin/python scripts/speech_report.py --voices 5   # 5 past answers said by every voice: timed, saved as WAVs

Listening: while ``assistant.stt_shadow`` names another service and ``assistant.log_words`` is on, the log has what
each service heard in every turn. The report counts how often they agree, which one missed turns, which was first
and which failed. The logs can't say who was *right* when they differ (the sound is never kept): ``--judge`` shows
you those turns, with LittleBot's answer, as A and B in a random order and counts your picks.

Speaking: only one voice answers at a time, so the log has times only for the voices that really spoke.
``--voices N`` sends the last N different answers from the log (sample sentences when it has none) to every
voice in ``assistant.tts`` (it costs a few credits with each service, and each gets those words) and saves the
sound in data/speech_test/ to listen to. Nothing is played. The cloud switch on the Privacy page is respected.

Reads data/logs/littlebot.log* and the service's journal (``--no-journal``: only the files).
"""

from __future__ import annotations

import argparse
import ast
import asyncio
import contextlib
import datetime as dt
import json
import random
import re
import shutil
import statistics
import subprocess
import sys
import time
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any, Callable, Iterable

ROOT = Path(__file__).resolve().parents[1]
for _p in (ROOT, ROOT / "scripts"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from stt_compare import LINE as COMPARE  # noqa: E402
from stt_compare import _words, pair  # noqa: E402

Record = tuple[dt.datetime, str]
Turn = tuple[dt.datetime, dict[str, str]]

STT_FAILED = re.compile(r"^assistant stt: (\w+) (?:stopped|did not connect|failed) \((.+?)\)")
TTS_FAILED = re.compile(r"^assistant tts: (\w+) (?:failed(?: mid-sentence)? \((.+?)\)|is (out of credits))")
TURN = re.compile(r"^assistant turn: by=(\S+) stt=(\S+) first_text_ms=(\d+|None) first_audio_ms=(-?\d+|None) .*?tts=(\S+)")
NOT_COMPARED = re.compile(r"^assistant stt: the (.+) comparison needs assistant\.log_words")
READY = re.compile(r"^assistant stt: (?:none configured|(?:assemblyai|elevenlabs|vosk|deepgram|cartesia|openai)"
                   r"(?: \([^)]*\))?(?:, .*|;.*|$))")
LISTENING = re.compile(r"^assistant: listening \d+ ms after the wake word \(speech-to-text: (\w+);")
SWITCHED = re.compile(r"^assistant: speech-to-text (\w+) failed")
ENDED = re.compile(r"^assistant: their turn ended \(.*?, (\d+) ms after their voice stopped")
NO_TURN = re.compile(r"^assistant no turn: stt=(\S+) .*?\bvoice_s=([\d.]+)")
SAID = re.compile(r"^assistant: said (.*)$", re.DOTALL)
MAX_CHARS = 220  # of an answer, for --voices: a couple of sentences
FIRST_SOUND_S = 10.0  # --voices: a voice gets this long to start ...
WHOLE_S = 20.0  # ... and this long to finish
MIN_TURNS = 20  # fewer than this say little
SPOKE_S = 1.0  # a chat with no turn, though this much sound louder than a quiet room was heard
# --voices when the log has no past answers: the kind of thing LittleBot says
SAMPLES = (
    "Good morning! It's twelve degrees outside, with a little rain this afternoon.",
    "The sky looks blue because air scatters blue light more than red light.",
    "Okay, I've set a timer for ten minutes.",
    "Once upon a time, a tiny robot found a star that had fallen asleep in the garden.",
    "I'm not sure I heard that. Could you say it again?",
)


# ------------------------------------------------------------------ reading
def parse(lines: Iterable[str]) -> list[Record]:
    """The assistant's log lines, oldest first, each once (the file and the journal hold the same ones)."""
    seen: set[Record] = set()
    for raw in lines:
        if '"assistant' not in raw:
            continue
        try:
            d = json.loads(raw[raw.index("{"):].replace("\x00", ""))
            msg = str(d["msg"])
            if msg.startswith("assistant"):
                seen.add((dt.datetime.fromisoformat(str(d["ts"])), msg))
        except (ValueError, KeyError, TypeError):
            continue
    return sorted(seen)


def read_logs(folder: Path, journal: bool) -> list[Record]:
    lines: list[str] = []
    for path in folder.glob("littlebot.log*"):
        with contextlib.suppress(OSError):
            lines += path.read_text(encoding="utf-8", errors="replace").splitlines()
    if journal and shutil.which("journalctl"):
        with contextlib.suppress(OSError, subprocess.TimeoutExpired):
            p = subprocess.run(["journalctl", "--user-unit", "littlebot", "-o", "cat", "--no-pager", "-q"],
                               capture_output=True, text=True, errors="replace", timeout=60, check=False)
            lines += p.stdout.splitlines()
    return parse(lines)


def _literal(text: str) -> str | None:
    try:
        return str(ast.literal_eval(text))
    except (ValueError, SyntaxError):
        return None


def heard_rows(recs: list[Record]) -> list[tuple[dt.datetime, str, str]]:
    out = []
    for ts, msg in recs:
        m = COMPARE.match(msg)
        said = _literal(m.group(2)) if m else None
        if m and said is not None:
            out.append((ts, m.group(1), said))
    return out


def answers(recs: list[Record]) -> list[tuple[dt.datetime, str]]:
    out = []
    for ts, msg in recs:
        m = SAID.match(msg)
        said = _literal(m.group(1)) if m else None
        if said:
            out.append((ts, said))
    return out


# ------------------------------------------------------------------ listening
def split_turns(turns: list[Turn], names: list[str]) -> tuple[list[Turn], list[Turn], list[Turn]]:
    """(heard the same, heard differently, not heard by every service)."""
    same, differ, partial = [], [], []
    for turn in turns:
        heard = turn[1]
        if len(heard) < len(names):
            partial.append(turn)
        elif len({_words(v) for v in heard.values()}) == 1:
            same.append(turn)
        else:
            differ.append(turn)
    return same, differ, partial


def leads(rows: list[tuple[dt.datetime, str, str]], turns: list[Turn]) -> dict[str, list[float]]:
    """How long after the quickest service each one had its final words, per turn that all of them heard (ms)."""
    at = {(name, said): [] for _, name, said in rows}
    for ts, name, said in rows:
        at[(name, said)].append(ts)
    out: dict[str, list[float]] = defaultdict(list)
    for start, heard in turns:
        times = {n: min((t for t in at[(n, said)] if t >= start), default=start) for n, said in heard.items()}
        first = min(times.values())
        for name, t in times.items():
            out[name].append((t - first).total_seconds() * 1000)
    return out


def report_compared(recs: list[Record]) -> None:
    """When a second service really listened alongside, from the lines LittleBot writes when it gets its ears ready."""
    spans: list[list[Any]] = []  # [what, first seen, last seen], a new one each time it changes
    off: str | None = None
    for ts, msg in recs:
        if m := NOT_COMPARED.match(msg):
            off = f"NOT compared: {m.group(1)} was chosen, but writing the words in the log was off"
            continue
        if not (m := READY.match(msg)):
            continue
        listens = re.search(r"; (.+) also listens?, to compare$", msg)
        what = f"compared: {listens.group(1)} listened too" if listens else off or "NOT compared: no second service"
        off = None
        if spans and spans[-1][0] == what:
            spans[-1][2] = ts
        else:
            spans.append([what, ts, ts])
    if spans:
        print("  Was a second service listening? (from LittleBot's start-ups)")
        for what, first, last in spans[-8:]:
            print(f"    {first:%d %b %H:%M} - {last:%d %b %H:%M}  {what}")
        print()


def report_answered(recs: list[Record]) -> None:
    """Each service on its own, over the chats it really listened to. They heard different turns, on different days."""
    turns: dict[str, list[dt.datetime]] = defaultdict(list)
    chats: Counter[str] = Counter()
    nothing: Counter[str] = Counter()
    ends: dict[str, list[int]] = defaultdict(list)
    now: str | None = None  # the service listening at this point of the log
    waiting: list[int] = []  # turns that ended while it wasn't known which one listened (just switched)
    for ts, msg in recs:
        if m := LISTENING.match(msg):
            now, waiting = m.group(1), []
            chats[now] += 1
        elif SWITCHED.match(msg):
            now, waiting = None, []
        elif m := ENDED.match(msg):
            (ends[now] if now else waiting).append(int(m.group(1)))
        elif m := TURN.match(msg):
            if now is None:
                now = m.group(2)
                ends[now] += waiting
                waiting = []
            turns[m.group(2)].append(ts)
        elif (m := NO_TURN.match(msg)) and float(m.group(2)) >= SPOKE_S:
            nothing[m.group(1)] += 1
    names = [n for n in {**turns, **chats} if n not in ("-", "none")]
    if not names:
        return
    failed = Counter(m.group(1) for _, msg in recs if (m := STT_FAILED.match(msg)))
    print("  Each on the chats it really listened to:")
    print(f"  {'service':12}{'used':>17}{'chats':>7}{'answers':>9}{'no words':>10}{'failures':>10}"
          f"{'turn ends after, median ms':>28}{'slowest tenth':>15}")
    for n in sorted(names, key=lambda n: -len(turns[n])):
        used = f"{turns[n][0]:%d %b} - {turns[n][-1]:%d %b}" if turns[n] else "-"
        w = sorted(ends[n])
        mid = f"{statistics.median(w):.0f}" if w else "-"
        slow = f"{w[int(0.9 * (len(w) - 1))]}" if len(w) >= 10 else "-"
        print(f"  {n:12}{used:>17}{chats[n]:7}{len(turns[n]):9}{nothing[n]:10}{failed[n]:10}{mid:>28}{slow:>15}")
    print("  'no words': something was loud enough to be speech, but no turn came of it (it can be the TV).")
    print("  'turn ends after': from their voice stopping to LittleBot knowing they finished.\n")


def report_listening(recs: list[Record]) -> list[Turn]:
    print("LISTENING (speech-to-text)")
    report_answered(recs)
    report_compared(recs)
    failed = Counter(m.groups() for _, msg in recs if (m := STT_FAILED.match(msg)))
    rows = heard_rows(recs)
    names = sorted({n for _, n, _ in rows})
    differ: list[Turn] = []
    if len(names) < 2:
        print("  No side-by-side turns in these logs" + (f" (only {names[0]})." if names else "."))
        print("  They need assistant.log_words: true (\"Log the words\" on the Assistant page) and a second service "
              "in assistant.stt_shadow, both while you talk to it.")
    else:
        turns = pair(rows)
        same, differ, partial = split_turns(turns, names)
        late = leads(rows, same + differ)
        print(f"  {len(turns)} turns: {len(same)} heard the same, {len(differ)} differently, "
              f"{len(partial)} not by all of them\n")
        print(f"  {'service':12}{'turns heard':>12}{'missed':>8}{'words first':>13}{'median ms behind':>18}{'failures':>10}")
        for n in names:
            got = sum(n in heard for _, heard in turns)
            behind = late.get(n, [])
            first = f"{100 * sum(b == 0 for b in behind) / len(behind):.0f} %" if behind else "-"
            mid = f"{statistics.median(behind):.0f}" if behind else "-"
            print(f"  {n:12}{got:12}{len(turns) - got:8}{first:>13}{mid:>18}"
                  f"{sum(c for (who, _), c in failed.items() if who == n):10}")
        print("\n  'missed' can also be a turn the other one cut in two, or a noise it made words of.")
        if len(turns) < MIN_TURNS:
            print(f"  Fewer than {MIN_TURNS} turns: too few to choose by.")
        if differ:
            print(f"  Who was right in the {len(differ)} different ones: --judge {min(len(differ), 30)}")
    for (who, why), c in failed.most_common():
        print(f"  failed: {who} {c}x ({why})")
    return differ


def judge(differ: list[Turn], said: list[tuple[dt.datetime, str]], limit: int, *,
          ask: Callable[[str], str] = input, rng: random.Random | None = None) -> Counter[str]:
    """The turns they heard differently, names hidden: which one is right? Returns the picks per service."""
    rng = rng or random.Random()
    picks: Counter[str] = Counter()
    chosen = sorted(rng.sample(differ, min(limit, len(differ))), key=lambda t: t[0])
    print(f"\nWHO HEARD RIGHT? {len(chosen)} turns. A letter: that one is right; Enter: can't tell; "
          "n: none is; q: stop.")
    for i, (ts, heard) in enumerate(chosen, 1):
        names = list(heard)
        rng.shuffle(names)
        letters = dict(zip("abcdefg", names))
        print(f"\n{i}/{len(chosen)}  {ts:%d %b %H:%M}")
        for letter, name in letters.items():
            print(f"   {letter.upper()}: {heard[name]}")
        reply = next((s for t, s in said if 0 <= (t - ts).total_seconds() < 60), None)
        if reply:
            print(f"   (LittleBot answered: {reply[:150]})")
        try:
            key = ask("   > ").strip().lower()
        except (EOFError, KeyboardInterrupt):
            key = "q"
        if key == "q":
            break
        picks["none was right" if key == "n" else letters.get(key, "can't tell")] += 1
    print("\nYour picks: " + (", ".join(f"{n} {c}" for n, c in picks.most_common()) or "none"))
    return picks


# ------------------------------------------------------------------ speaking
def report_speaking(recs: list[Record]) -> None:
    print("\nSPEAKING (voices), as they really answered")
    waits: dict[str, list[int]] = defaultdict(list)
    count: Counter[str] = Counter()
    for _, msg in recs:
        m = TURN.match(msg)
        if not m or m.group(5) == "-":
            continue
        who, text_ms, audio_ms, voices = m.group(1), m.group(3), m.group(4), m.group(5).split(",")
        count.update(set(voices))
        if who == "brain" and len(voices) == 1 and "None" not in (text_ms, audio_ms) and int(audio_ms) >= int(text_ms):
            waits[voices[0]].append(int(audio_ms) - int(text_ms))
    failed = Counter((m.group(1), m.group(2) or m.group(3)) for _, msg in recs if (m := TTS_FAILED.match(msg)))
    if not count:
        print("  No answers in these logs.")
    else:
        print(f"  {'voice':12}{'answers':>9}{'text to sound, median ms':>26}{'slowest tenth':>15}{'failures':>10}")
        for n, c in count.most_common():
            w = sorted(waits.get(n, []))
            mid = f"{statistics.median(w):.0f}" if w else "-"
            slow = f"{w[int(0.9 * (len(w) - 1))]}" if len(w) >= 10 else "-"
            print(f"  {n:12}{c:9}{mid:>26}{slow:>15}{sum(k for (who, _), k in failed.items() if who == n):10}")
        print("  Text to sound also holds the rest of the first sentence being written.")
        if len(count) < 2:
            print("  Only one voice has spoken, so there is nothing to compare here: use --voices.")
    for (who, why), c in failed.most_common():
        print(f"  failed: {who} {c}x ({why})")


def shorten(text: str) -> str:
    """At most ``MAX_CHARS`` of an answer, ending with a whole sentence where there is one."""
    text = " ".join(text.split())
    if len(text) <= MAX_CHARS:
        return text
    cut = text[:MAX_CHARS]
    end = max(cut.rfind(c) for c in (". ", "? ", "! "))
    return cut[:end + 1] if end > 0 else cut.rsplit(" ", 1)[0]


def build_context(mode: str) -> Any:
    from littlebot.core.config import load_config
    from littlebot.core.context import build_core_context
    from littlebot.hardware.system import MockSystemMonitor

    return build_core_context(load_config(mode=mode), monitor=MockSystemMonitor())


async def say_once(chain: Any, voice: Any, text: str) -> dict[str, Any]:
    """One voice says ``text``: ms to its first sound and to the end, the sound (48 kHz), or the error's kind."""
    import numpy as np

    chunks: list[Any] = []
    first: float | None = None
    t0 = time.monotonic()
    try:
        async with asyncio.timeout(WHOLE_S), contextlib.aclosing(
                chain._one(voice, chain._respell(text), FIRST_SOUND_S)) as sound:
            async for chunk in sound:
                first = first if first is not None else (time.monotonic() - t0) * 1000
                chunks.append(chunk)
    except Exception as e:  # noqa: BLE001 - one voice's failure is its result
        return {"error": str(getattr(e, "kind", "") or type(e).__name__)}
    if not chunks:
        return {"error": "no sound"}
    return {"first_ms": first, "total_ms": (time.monotonic() - t0) * 1000, "samples": np.concatenate(chunks)}


async def try_voices(chain: Any, texts: list[str], out: Path) -> dict[str, list[dict[str, Any]]]:
    """Every usable voice says every text, taking turns at going first. The sound goes to ``out``."""
    from littlebot.audio.dsp import write_wav

    ready = []
    for v in chain.providers:
        why = chain._why_not(v)
        if why:
            print(f"  {v.name}: not tried ({why})")
        else:
            ready.append(v)
    results: dict[str, list[dict[str, Any]]] = {v.name: [] for v in ready}
    for v in ready:  # connections open first, as on the robot
        with contextlib.suppress(Exception):
            await asyncio.wait_for(v.warm(), 5.0)
    for i, text in enumerate(texts):
        print(f"  {i + 1}: {text}")
        for v in ready[i % len(ready):] + ready[:i % len(ready)] if ready else []:
            r = await say_once(chain, v, text)
            if "samples" in r:
                write_wav(out / f"{i + 1:02d}-{v.name}.wav", r["samples"], chain.sample_rate)
                r["audio_s"] = len(r.pop("samples")) / chain.sample_rate
            results[v.name].append(r)
    return results


def report_voices(results: dict[str, list[dict[str, Any]]], out: Path) -> None:
    print(f"\n  {'voice':12}{'said':>6}{'failed':>8}{'first sound, median ms':>24}{'slowest':>9}{'speech, s':>11}")
    good = {n: [r for r in rs if "error" not in r] for n, rs in results.items()}
    for n in sorted(results, key=lambda n: statistics.median(r["first_ms"] for r in good[n]) if good[n] else 1e9):
        firsts = [r["first_ms"] for r in good[n]]
        mid, slow = (f"{statistics.median(firsts):.0f}", f"{max(firsts):.0f}") if firsts else ("-", "-")
        print(f"  {n:12}{len(firsts):6}{len(results[n]) - len(firsts):8}{mid:>24}{slow:>9}"
              f"{sum(r['audio_s'] for r in good[n]):11.1f}")
        for why, c in Counter(r["error"] for r in results[n] if "error" in r).items():
            print(f"      {c}x {why}")
    print(f"\n  Listen and choose: {out}/<sentence>-<voice>.wav")


async def voices(recs: list[Record], n: int, mode: str, out: Path) -> int:
    texts = list(dict.fromkeys(shorten(s) for _, s in reversed(answers(recs))))[:n]
    if texts:
        print(f"\nEVERY VOICE, the last {len(texts)} different answers")
    else:
        texts = list(SAMPLES[:n])
        print(f"\nEVERY VOICE, {len(texts)} sample sentences (no past answers in these logs: they are kept only with "
              "assistant.log_words: true)")
    from littlebot.assistant.tts import build_tts_chain

    ctx = build_context(mode)
    chain = build_tts_chain(ctx)
    try:
        report_voices(await try_voices(chain, texts, out), out)
    finally:
        await chain.aclose()
    return 0


# ------------------------------------------------------------------ main
def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--judge", type=int, default=0, metavar="N", help="pick who heard right in N differing turns")
    ap.add_argument("--voices", type=int, default=0, metavar="N",
                    help="have every voice say the last N answers (uses credits; saves WAVs)")
    ap.add_argument("--logs", default=str(ROOT / "data" / "logs"), help="the log folder")
    ap.add_argument("--no-journal", action="store_true", help="read only the log files")
    ap.add_argument("--mode", default="pi", help="LittleBot's mode, for --voices (default: pi)")
    args = ap.parse_args(argv)
    recs = read_logs(Path(args.logs), not args.no_journal)
    if not recs:
        print(f"No assistant lines in {args.logs} or the journal.")
        return 1
    print(f"Logs from {recs[0][0]:%d %b %H:%M} to {recs[-1][0]:%d %b %H:%M} "
          f"({len({ts.date() for ts, _ in recs})} days with lines)\n")
    differ = report_listening(recs)
    report_speaking(recs)
    if args.judge > 0 and differ:
        judge(differ, answers(recs), args.judge)
    elif args.judge > 0:
        print("\nNothing to judge: no turns that two services heard differently.")
    if args.voices > 0:
        return asyncio.run(voices(recs, args.voices, args.mode, ROOT / "data" / "speech_test"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
