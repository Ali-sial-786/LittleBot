"""Stand-alone "wheels stopped, servos limp" command for v5's RP2040 base.

    python -m littlebot.motion off                       # the base on /dev/ttyAMA0
    python -m littlebot.motion off --port /dev/ttyAMA0
    python -m littlebot.motion off --simulate            # a pretend base (works anywhere)

Used by scripts/safe_shutdown.sh when the app had to be killed and could not make the motors safe itself. The
base's firmware keeps holding the servos where they were told until it hears ``OFF``, so this sends ``STOP`` (the
wheels) and ``OFF`` (every servo limp). It never moves anything, so it needs no arming. Nothing else may hold the
port meanwhile (LittleBot must be stopped). Exit codes: 0 = done (or there is no such port, so nothing can be
driving the motors through it), 1 = the port is there but the base did not take the commands.
"""

from __future__ import annotations

import argparse
import os
import sys
from typing import Callable, Sequence

from littlebot.motion.rp2040 import LinkError, RP2040Link

OFF_LINES = ("STOP", "OFF")


def switch_off(link: RP2040Link) -> None:
    """Wheels stopped, then every servo limp."""
    for line in OFF_LINES:
        link.send(line)


class _PretendLink:
    def __init__(self) -> None:
        self.port = "simulated"
        self.lines: list[str] = []

    def send(self, line: str) -> None:
        self.lines.append(line)

    def close(self) -> None:
        pass


def main(argv: Sequence[str] | None = None, *, opener: Callable[[str], int] | None = None) -> int:
    p = argparse.ArgumentParser(prog="python -m littlebot.motion", description=__doc__.split("\n\n")[0])
    sub = p.add_subparsers(dest="command", required=True)
    off = sub.add_parser("off", help="stop the wheels and make every servo limp")
    off.add_argument("--port", default="/dev/ttyAMA0", help="the base's UART (default /dev/ttyAMA0)")
    off.add_argument("--simulate", action="store_true", help="use a pretend base instead of the UART")
    args = p.parse_args(argv)

    if args.simulate:
        fake = _PretendLink()
        switch_off(fake)  # type: ignore[arg-type]
        print(f"simulated base: sent {', '.join(fake.lines)} (wheels stopped, servos limp)")
        return 0

    if opener is None and not os.path.exists(args.port):
        print(f"motors off: skipped - {args.port} not found (no RP2040 base on this machine)")
        return 0
    try:
        link = RP2040Link(args.port, opener=opener, probe_s=1.0)
    except LinkError as e:
        print(f"motors off: FAILED - {e}. Switch the robot OFF at its battery switch.", file=sys.stderr)
        return 1
    try:
        switch_off(link)
    except LinkError as e:
        print(f"motors off: FAILED to send to the base ({e}). Switch the robot OFF at its battery switch.",
              file=sys.stderr)
        return 1
    finally:
        link.close()
    print(f"motors off: the base on {args.port} stopped the wheels and made the servos limp")
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
