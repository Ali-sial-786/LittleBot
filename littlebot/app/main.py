"""LittleBot command-line entry point.

    python -m littlebot                       # desktop simulation (default)
    python -m littlebot --mode offline        # offline demo, no keys / network / devices
    python -m littlebot --mode pi             # Raspberry Pi with real USB devices
    python -m littlebot --headless            # no window (dashboard only)
    python -m littlebot --fullscreen --scale 1
"""

from __future__ import annotations

import argparse
import contextlib
import faulthandler
import logging
import os
import sys
import tempfile
import threading
from typing import Any, Callable, Sequence

from littlebot import __version__
from littlebot.app import restart  # (it keeps the environment LittleBot was started with, so nothing changes it before)

# How a trial start (--trial, --run-for) ends when LittleBot runs, but not all of it; scripts/update.py goes by both.
NOT_ALL_PARTS, PARTS = 3, "parts that didn't start: "
# A trial opens no device and no port anybody else can reach, whatever the settings say. (What a parent switched off in
# Privacy is in the database, which a trial doesn't look at: so the camera and the microphone stay closed.)
TRIAL = ("--mode", "offline", "--headless", "--port", "0", "--run-for", "4")
NO_DEVICES: dict[str, Any] = {
    "audio": {"microphone": {"backend": "mock"}, "speaker": {"backend": "mock"}}, "camera": {"backend": "mock"},
    "capture": {"buffer_enabled": False}, "power": {"monitor": "none"},
    "motion": {"physical_enabled": False, "servo_output": "off", "drive": {"backend": "mock"}},
    "dashboard": {"enabled": True, "lan_access": False, "remote": "off"}}
# LittleBot ends within this, whatever hangs: after 20 s (TimeoutStopSec) systemd ends it, and then starts it again as
# after a crash, also when it was told to shut down.
END_WITHIN_S = 17.0  # everything stopped and tidied up
EXIT_WITHIN_S = 2.0  # then nothing is left to do; some library's thread may still not want to end


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="littlebot", description="LittleBot companion robot")
    p.add_argument("--mode", choices=["simulation", "pi", "offline"], default=None,
                   help="operating mode (default: LITTLEBOT_MODE env or 'simulation')")
    p.add_argument("--config", help="extra YAML config file to layer on top")
    p.add_argument("--headless", action="store_true", help="run without a window")
    p.add_argument("--fullscreen", action="store_true", help="fullscreen face window")
    p.add_argument("--scale", type=float, help="window scale factor (desktop)")
    p.add_argument("--no-dashboard", action="store_true", help="do not start the parent dashboard")
    p.add_argument("--port", type=int, help="dashboard port (0: any free one)")
    p.add_argument("--lan", action="store_true", help="allow dashboard access from the local network (opt-in)")
    p.add_argument("--data-dir", help="where to keep the settings database and logs")
    p.add_argument("--debug", action="store_true", help="debug logging + face debug overlay")
    p.add_argument("--demo", action="store_true", help="loop the face demo animation sequence")
    p.add_argument("--run-for", type=float, default=None, help="exit after N seconds (smoke tests)")
    p.add_argument("--trial", action="store_true", help="start for a few seconds in a folder of its own, without any "
                   "device, screen or internet, and say which parts don't start (scripts/update.py)")
    p.add_argument("--version", action="version", version=f"LittleBot {__version__}")
    return p


def overrides_from_args(args: argparse.Namespace) -> dict[str, Any]:
    o: dict[str, Any] = {}
    display: dict[str, Any] = {}
    if args.headless:
        display["headless"] = True
    if args.fullscreen:
        display["fullscreen"] = True
    if args.scale:
        display["scale"] = args.scale
    if args.debug:
        display["show_debug"] = True
        o["logging"] = {"level": "DEBUG"}
    if display:
        o["display"] = display
    dash: dict[str, Any] = {}
    if args.no_dashboard:
        dash["enabled"] = False
    if args.port is not None:
        dash["port"] = args.port
    if args.lan:
        dash["lan_access"] = True
    if dash:
        o["dashboard"] = dash
    if args.data_dir:
        o["data_dir"] = args.data_dir
    return o


def _end_in_time(robot: Any, ended: threading.Event, code: Callable[[], int], within: float | None = None) -> None:
    """When something hangs while LittleBot ends (a library, a device), it ends all the same, and as it was asked to:
    "Shut down" must not become a restart."""
    robot.shutdown_event.wait()
    if ended.wait(END_WITHIN_S if within is None else within):
        return
    logging.getLogger("littlebot").error("something hangs while LittleBot ends; it ends now")

    def last_things() -> None:
        with contextlib.suppress(Exception):
            faulthandler.dump_traceback(all_threads=True)  # where it hangs
        with contextlib.suppress(Exception):  # the wheels and servos first of all stop when LittleBot does
            robot.ctx.motion.emergency_stop("shutdown")

    t = threading.Thread(target=last_things, name="last-things", daemon=True)
    t.start()
    t.join(1.0)
    os._exit(restart.settle(code()))


def run() -> None:
    """LittleBot as a program (``python -m littlebot``)."""
    restart.reap()
    code = restart.settle(main())
    last = threading.Timer(EXIT_WITHIN_S, os._exit, args=(code,))
    last.daemon = True
    last.start()
    raise SystemExit(code)


def main(argv: Sequence[str] | None = None, *, overrides: dict[str, Any] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.trial:
        with tempfile.TemporaryDirectory(prefix="littlebot-trial-", ignore_cleanup_errors=True) as tmp:
            return main([*TRIAL, "--data-dir", tmp], overrides=NO_DEVICES)
    # The database (password hash, sessions, child profile) and logs are private to this user.
    os.umask(0o077)
    # What every thread was doing goes to the journal when LittleBot crashes in a library, or when systemd ends it
    # because it hangs (littlebot/core/watchdog.py).
    with contextlib.suppress(Exception):  # no real stderr (tests)
        faulthandler.enable()

    from littlebot.core.config import deep_merge, load_config
    from littlebot.core.logging_setup import setup_logging

    cfg = load_config(mode=args.mode, config_file=args.config,
                      overrides=deep_merge(overrides_from_args(args), overrides or {}))
    if cfg.display.headless:
        os.environ.setdefault("SDL_VIDEODRIVER", "dummy")
    setup_logging(cfg.logging, cfg.data_path)
    log = logging.getLogger("littlebot")
    log.info("LittleBot %s starting (mode=%s, python=%s)", __version__, cfg.mode.value, sys.version.split()[0])

    from littlebot.app import deep_sleep
    from littlebot.app.robot import LittleBot
    from littlebot.app.signals import EndSignals

    try:
        nap = deep_sleep.at_start(cfg.data_path)
        robot = LittleBot.create(cfg) if nap is None else LittleBot.create(cfg, deep_sleep=nap)
    except Exception:  # noqa: BLE001
        log.exception("could not build LittleBot")
        return 2

    ends = EndSignals(robot.request_shutdown)

    if args.run_for:
        threading.Timer(args.run_for, robot.request_shutdown, args=("--run-for elapsed",)).start()

    exit_code = 0
    broken: list[str] = []

    def _end() -> int:
        """What LittleBot's end is to mean for whoever started it (and the Pi switched off, if that was the wish)."""
        if getattr(robot, "poweroff_requested", False):
            # The battery is empty or too hot (littlebot/power): everything has stopped and the database is
            # closed, so switching the Pi off now is as safe as the power button.
            from littlebot.power.shutdown import power_off_system

            power_off_system(cfg.power.poweroff_command)
            return exit_code
        if exit_code == 0 and getattr(robot, "again", False):
            return restart.AGAIN
        if exit_code == 0 and robot.restart_requested:
            from littlebot.app.robot import RESTART_EXIT_CODE

            log.info("exiting with code %d so the service manager restarts LittleBot", RESTART_EXIT_CODE)
            return RESTART_EXIT_CODE
        return exit_code

    ended = threading.Event()
    threading.Thread(target=_end_in_time, args=(robot, ended, _end), name="end-in-time", daemon=True).start()
    try:
        robot.start()
        if cfg.display.headless:
            robot.shutdown_event.wait()
        elif nap is not None:
            from littlebot.face.dark import run_dark

            run_dark(robot)
        else:
            from littlebot.face.display import run_display

            run_display(robot, demo=args.demo)  # blocks on the main thread until quit
        if args.run_for:
            broken = robot.broken()
    except KeyboardInterrupt:
        pass
    except Exception:  # noqa: BLE001
        log.exception("fatal error")
        exit_code = 1
    finally:
        robot.shutdown("exit")
        ended.set()
        ends.close()  # from here on a SIGTERM may end the process at once: everything has stopped
    if broken:
        print(f"LittleBot: {PARTS}{', '.join(broken)}", file=sys.stderr, flush=True)
        return NOT_ALL_PARTS
    return _end()


if __name__ == "__main__":  # pragma: no cover
    run()
