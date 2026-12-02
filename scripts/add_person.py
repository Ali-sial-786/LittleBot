#!/usr/bin/env python3
"""Add someone to LittleBot's Who's who from a shell (the same list as the dashboard's Profile page).

    .venv/bin/python scripts/add_person.py Sam "Ali's nephew" --child
    .venv/bin/python scripts/add_person.py Grandma "Amara's grandma"
    .venv/bin/python scripts/add_person.py --list

``--child``: a child who talks to LittleBot (a nephew or niece who visits). LittleBot then chats with them as with
a child, asks about their day, and keeps its own memories about them (docs/ASSISTANT.md, "The people it knows").
Someone already on the list (the same name) is updated instead of added twice. No restart is needed: the list is
read fresh for every chat. Face samples and a voice recording are still taken on the dashboard; without them they
are recognised once they say "I'm Sam".
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("name", nargs="?", help="their name, as LittleBot should say it")
    ap.add_argument("role", nargs="?", default="", help='who they are, in a few words ("dad", "Ali\'s nephew")')
    ap.add_argument("--child", action="store_true", help="a child who talks to LittleBot")
    ap.add_argument("--list", action="store_true", help="show who is on the list")
    ap.add_argument("--mode", default="pi", help="the config mode (default: pi)")
    ap.add_argument("--db", type=Path, default=None, help="the database file (default: the config's data folder)")
    args = ap.parse_args(argv)

    from littlebot.core.storage import Database
    from littlebot.vision.faces import PeopleStore

    path = args.db
    if path is None:
        from littlebot.core.config import load_config

        path = Path(load_config(mode=args.mode, use_dotenv=False, environ={}).data_path) / "littlebot.db"
    store = PeopleStore(Database(path))

    def show() -> None:
        people = store.people()
        if not people:
            print("Nobody is on the list yet.")
        for p in people:
            bits = [b for b in (p["role"], "a child who talks to LittleBot" if p["child"] else "") if b]
            print(f"  {p['name']}" + (f" ({', '.join(bits)})" if bits else ""))

    if args.list or not args.name:
        show()
        return 0 if args.list else 2
    try:
        same = [p for p in store.people() if p["name"].lower() == args.name.strip().lower()]
        if len(same) > 1:
            print(f"Two people are called {args.name}: change them on the dashboard's Profile page.")
            return 1
        if same:
            store.update_person(same[0]["id"], role=args.role or None, child=args.child or None)
            print(f"{same[0]['name']} was on the list already: updated.")
        else:
            person = store.add_person(args.name, args.role, child=args.child)
            print(f"Added {person['name']}.")
    except (ValueError, KeyError) as e:
        print(f"Not added: {e}")
        return 1
    show()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
