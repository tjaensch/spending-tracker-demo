"""Deliberate habits: merchants you spend on on purpose. They stay in every total but are never suggested for cutting."""
from __future__ import annotations

import argparse
import sys
from datetime import date

from . import store
from .config import data_dir


def match(merchant_key: str, habits: list[dict]) -> bool:
    key = merchant_key.upper()
    return any(h["merchant"].upper() in key for h in habits)


def add(habits: list[dict], merchant: str, note: str, today: date) -> dict:
    merchant = merchant.strip().upper()
    if not merchant:
        raise ValueError("merchant is empty")
    for h in habits:
        if h["merchant"].upper() == merchant:
            h["note"] = note or h.get("note", "")
            return h
    h = {"merchant": merchant, "note": note, "added": today.isoformat()}
    habits.append(h)
    return h


def main() -> int:
    p = argparse.ArgumentParser(prog="tracker.habits")
    sub = p.add_subparsers(dest="cmd", required=True)
    a = sub.add_parser("add", help="e.g.: add 'corner deli' --note 'weekday lunch'")
    a.add_argument("merchant", help="part of the merchant name, matched case-insensitively")
    a.add_argument("--note", default="")
    r = sub.add_parser("remove")
    r.add_argument("merchant")
    sub.add_parser("list")
    args = p.parse_args()
    path = data_dir() / "habits.json"
    habits = store.load(path, [])
    if args.cmd == "list":
        for h in habits:
            print(f"{h['merchant']:<32} {h.get('note', '')}")
        return 0
    if args.cmd == "remove":
        habits = [h for h in habits if h["merchant"].upper() != args.merchant.strip().upper()]
    else:
        try:
            print(f"added {add(habits, args.merchant, args.note, date.today())['merchant']}")
        except ValueError as e:
            print(f"error: {e}", file=sys.stderr)
            return 1
    store.save(path, habits)
    return 0


if __name__ == "__main__":
    sys.exit(main())
