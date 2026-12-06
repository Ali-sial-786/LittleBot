#!/usr/bin/env python3
"""Try LittleBot's traffic answer from a terminal on the robot (docs/TRAFFIC.md).

    .venv/bin/python scripts/check_traffic.py work                     # from home to a saved place
    .venv/bin/python scripts/check_traffic.py home "Pearson Airport"   # from, to
    .venv/bin/python scripts/check_traffic.py "Hamilton" "Niagara Falls"
    .venv/bin/python scripts/check_traffic.py --provider tomtom work   # ask only that service
    .venv/bin/python scripts/check_traffic.py --status                 # which keys are set, the saved places' names

It uses the robot's own traffic code (littlebot/info/traffic.py) with the robot's keys, saved places and Privacy
switch, so what you see is what LittleBot would say. It prints which service answered, how long that took and the
times. It never prints a key, and a saved place is shown by its name only, never its address.

Exit status: 0 = a traffic service answered, 1 = it was asked and couldn't answer, 2 = nothing could be asked (no
key, offline mode, or cloud communication is off in Privacy).
"""

from __future__ import annotations

import argparse
import asyncio
import sys
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

NOT_ASKED = frozenset({"switched_off", "offline", "cloud_off", "no_key", "bad_place", "no_origin", "private_address",
                       "same_place"})
KEYS_HELP = ("Add a TomTom key (free) or a Google Maps key on the dashboard (More, Keys), or with: "
             ".venv/bin/python scripts/set_key.py tomtom")


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="Ask LittleBot's traffic service how long a drive takes right now.")
    p.add_argument("places", nargs="*", metavar="PLACE",
                   help="one place (from home to it) or two (from, to): a saved place's name, a place's name, a town")
    p.add_argument("--provider", choices=("google", "tomtom"), help="ask only this service")
    p.add_argument("--status", action="store_true", help="say which keys are set and which places are saved, then stop")
    p.add_argument("--mode", default=None, help="LittleBot's mode (default: the robot's own; simulation on a desktop)")
    return p


def build_context(mode: str | None) -> Any:
    from littlebot.core.config import load_config  # noqa: PLC0415
    from littlebot.core.context import build_core_context  # noqa: PLC0415
    from littlebot.hardware.system import MockSystemMonitor  # noqa: PLC0415

    return build_core_context(load_config(mode=mode), monitor=MockSystemMonitor())


def print_status(svc: Any) -> None:
    st = svc.status()
    for p in st["providers"]:
        asked = f", asked {'first' if p['asked'] == 1 else 'next'}" if p["asked"] else ""
        print(f"  {p['label']:12s} {'key set' + asked if p['key_set'] else 'no key'}")
    names = [p["name"] for p in st["places"]]
    print(f"  Saved places: {', '.join(names) if names else 'none yet (dashboard: Settings, Traffic)'}")
    if st["blocked"]:
        print(f"  Can't ask right now: {st['blocked_detail']}.")
    elif st["answers_with"] == "map":
        print("  With no key, LittleBot shows Google Maps' directions on its screen and can't read the time out.")


async def run(args: argparse.Namespace, ctx: Any, svc: Any | None = None) -> int:
    from littlebot.info.traffic import TrafficError, get_traffic  # noqa: PLC0415

    svc = svc if svc is not None else get_traffic(ctx)
    if args.provider:
        ctx.config.traffic.providers = [args.provider]
    try:
        if args.status or not args.places:
            print("LittleBot's traffic services:")
            print_status(svc)
            if not args.status:
                print('Ask with: scripts/check_traffic.py "from" "to"   (or one place: from home to it)')
            return 0
        if len(args.places) > 2:
            print('Give one place (from home to it) or two: scripts/check_traffic.py "from" "to"')
            return 2
        origin, destination = ("", args.places[0]) if len(args.places) == 1 else args.places
        try:
            trip, town = await svc.trip(origin, destination)
            answer = await svc.answer(trip, town)
        except TrafficError as e:
            last = svc.last or {}
            asked = e.kind not in NOT_ASKED
            who = f"{_label(e.provider or last.get('provider'))}: " if asked else ""
            print(f"No answer. {who}{e}.")
            if asked and last.get("ms") is not None:
                print(f"  (result: {e.kind}, after {last['ms']} ms)")
            if e.kind == "no_key":
                print(KEYS_HELP)
            return 1 if asked else 2
        ms = (svc.last or {}).get("ms")
        print(f"{answer.source} answered{f' in {ms} ms' if ms is not None else ''}.")
        print(f"  Drive:       {_journey(answer)}")
        print(f"  Time now:    {answer.for_model()['drive_now'].removeprefix('about ')}")
        if answer.usual_minutes is not None:
            print(f"  Usual time:  {answer.usual_minutes} min ({answer.delay_words()})")
        else:
            print("  Usual time:  not given by the service")
        if answer.distance:
            print(f"  Distance:    {answer.distance}")
        if answer.route.via:
            print(f"  Main road:   {answer.route.via}")
        print(f'LittleBot would say: "{answer.spoken()}"')
        return 0
    finally:
        await svc.aclose()


def _label(provider: Any) -> str:
    from littlebot.info.traffic import SOURCES  # noqa: PLC0415

    return SOURCES.get(str(provider), "The traffic service")


def _journey(answer: Any) -> str:
    o, d = answer.trip.origin, answer.trip.destination
    start = f"{o.label} (the home town; no home address is saved)" if o.approximate else o.label
    return f"{start} to {d.label}"


def main(argv: list[str] | None = None, *, ctx: Any = None, svc: Any = None) -> int:
    args = build_parser().parse_args(argv)
    own = ctx is None
    if own:
        ctx = build_context(args.mode)
    try:
        return asyncio.run(run(args, ctx, svc))
    except KeyboardInterrupt:
        print("\nStopped.")
        return 1
    finally:
        if own:
            ctx.db.close()


if __name__ == "__main__":
    raise SystemExit(main())
