#!/usr/bin/env python3
"""Sign LittleBot in to Apple's Find My, so "find my phone" rings an iPhone for real (docs/FIND_PHONE.md).

    .venv/bin/python scripts/setup_find_my.py           # sign in, list the devices, ring one to try
    .venv/bin/python scripts/setup_find_my.py --list    # the devices LittleBot can ring
    .venv/bin/python scripts/setup_find_my.py --ring "Ali's iPhone"
    .venv/bin/python scripts/setup_find_my.py --remove  # sign out: the Apple ID and its session are deleted

Over ssh use -t: ssh -t alisial3@littlebot.local "cd ~/LittleBot && .venv/bin/python scripts/setup_find_my.py".
Needs the optional package once: .venv/bin/pip install -e '.[findmy]'

You type your Apple ID, its password (hidden) and the six-digit code Apple sends to your devices. The password
is used for this sign-in only and is never kept. What is kept, in data/icloud (readable only by you): the Apple
ID and the session Apple gave. That session is as good as being signed in to icloud.com, so treat the robot's
data folder like a key. Apple ends it after about two months: LittleBot then says so, and you run this again.
An app-specific password doesn't work for Find My. With Family Sharing, the family's devices are listed too.
"""
from __future__ import annotations

import argparse
import getpass
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from littlebot.skills import find_my_apple as apple  # noqa: E402

INSTALL = "Apple's Find My needs one more package: .venv/bin/pip install -e '.[findmy]'"


def data_folder() -> Path:
    from littlebot.core.config import load_config

    return Path(load_config(include_local=True).data_path) / apple.FOLDER


def show(devices: list[apple.AppleDevice]) -> None:
    if not devices:
        print("Find My shows no devices for this account.")
    for d in devices:
        notes = [n for n in (d.model, "" if d.online else "not reachable now", "" if d.can_ring else "can't ring") if n]
        print(f"  {d.name}" + (f"  ({', '.join(notes)})" if notes else ""))


def second_step(api: object, ask: object = input) -> bool:
    """Apple's second step for this sign-in: the six-digit code (or, for old accounts, a code by text)."""
    if getattr(api, "requires_2fa", False):
        with_request = getattr(api, "request_2fa_code", None)
        if callable(with_request):
            try:
                with_request()
            except Exception:  # noqa: BLE001 - Apple usually shows the code on its own
                pass
        code = str(ask("The six-digit code Apple just showed on your devices: ")).strip().replace(" ", "")
        if not api.validate_2fa_code(code):
            print("Apple didn't accept that code.")
            return False
        if not api.is_trusted_session:
            api.trust_session()
        return True
    if getattr(api, "requires_2sa", False):
        devices = list(api.trusted_devices)
        if not devices:
            print("Apple wants a verification code, but the account has no trusted device to send it to.")
            return False
        device = devices[0]
        if not api.send_verification_code(device):
            print("Apple couldn't send a verification code.")
            return False
        code = str(ask("The verification code Apple sent: ")).strip().replace(" ", "")
        if not api.validate_verification_code(device, code):
            print("Apple didn't accept that code.")
            return False
    return True


def sign_in(folder: Path) -> object | None:
    account = apple.read_account(folder)
    typed = input(f"Apple ID (the e-mail address){f' [{account}]' if account else ''}: ").strip() or account
    if not typed:
        print("No Apple ID given.")
        return None
    password = getpass.getpass("Its password (hidden, used once, never kept): ")
    if not password:
        print("No password given.")
        return None
    try:
        api = apple.make_service(typed, folder, password)
    except apple.AppleUnavailable:
        print(INSTALL)
        return None
    except Exception as e:  # noqa: BLE001 - pyicloud's own errors
        print(f"Apple refused the sign-in ({type(e).__name__}). Check the Apple ID and password. An app-specific "
              "password doesn't work here.")
        return None
    finally:
        del password
    if not second_step(api):
        return None
    apple.save_account(folder, typed)
    print("Signed in. The session is kept in data/icloud (only you can read it); the password is not kept.")
    return api


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--list", action="store_true")
    ap.add_argument("--ring", metavar="NAME", help="ring the device with this name")
    ap.add_argument("--remove", action="store_true")
    args = ap.parse_args(argv)
    folder = data_folder()
    if args.remove:
        print("Signed out: the Apple ID and its session are deleted." if apple.sign_out(folder)
              else "LittleBot wasn't signed in to Apple's Find My.")
        return 0
    api: object | None = None
    if args.list or args.ring:
        account = apple.read_account(folder)
        if not account:
            print("Not signed in yet: run this without --list or --ring first.")
            return 1
        try:
            api = apple.make_service(account, folder)
        except apple.AppleUnavailable as e:
            print(INSTALL if e.reason == "not_installed" else
                  "The sign-in has ended (Apple ends it after a while): run this again without --list or --ring.")
            return 1
    else:
        api = sign_in(folder)
        if api is None:
            return 1
    try:
        devices = apple.read_devices(api)
    except Exception as e:  # noqa: BLE001
        print(f"Find My didn't list the devices ({type(e).__name__}).")
        return 1
    print("LittleBot can ring:")
    show(devices)
    name = args.ring
    if not name and not args.list and devices:
        try:
            name = input("Ring one now to try (type its name, or just Enter to skip): ").strip()
        except EOFError:
            name = ""
    if name:
        from littlebot.skills.find_phone import pick

        found = pick(devices, "iPhone", None, name)
        if len(found) != 1:
            print(f"No single device is called {name!r}.")
            return 1
        try:
            api.devices[found[0].id].play_sound(subject=apple.MESSAGE)  # type: ignore[attr-defined]
        except Exception as e:  # noqa: BLE001
            print(f"It didn't ring ({type(e).__name__}).")
            return 1
        print(f"{found[0].name} should be ringing now.")
    if not args.list and not args.ring:
        print('Say "Hey LittleBot, find my phone". No restart is needed.')
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
