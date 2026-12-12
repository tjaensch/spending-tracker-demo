"""Action list with memory: AI proposals become tracked actions that you mark cancelled / reduced / kept.

- Decided merchants (cancelled, reduced, kept) are never proposed again.
- Open actions lapse automatically when the merchant stops charging.
- Savings are measured from real transactions: baseline monthly cost at proposal vs. what you spend afterwards.
"""
from __future__ import annotations

import argparse
import sys
from datetime import date, timedelta

from . import analysis, habits as habits_mod, store
from .config import data_dir

STATUSES = ("open", "cancelled", "reduced", "kept", "lapsed")
DECIDED = {"cancelled", "reduced", "kept"}
LAPSE_DAYS = 60


def decided(actions: list[dict]) -> list[dict]:
    return [{"merchant": a["merchant"], "status": a["status"], "note": a.get("note", "")} for a in actions if a["status"] in DECIDED]


def update(actions: list[dict], proposals: list[dict], costs: dict[str, float], txns: list[dict], today: date, habits: list[dict] | None = None) -> list[dict]:
    """Merge fresh AI proposals into the stored list and apply automatic lapsing."""
    by = {a["merchant"]: a for a in actions}
    for a in by.values():
        if a["status"] == "open" and habits_mod.match(a["merchant"], habits or []):
            a.update(status="kept", note=a.get("note") or "deliberate habit")
    for p in proposals:
        m = p["merchant"]
        if habits_mod.match(m, habits or []):
            continue
        a = by.get(m)
        if a and a["status"] in DECIDED:
            continue  # you already decided; never re-open
        if a is None:
            by[m] = {"merchant": m, "status": "open", "created": today.isoformat(), "baseline_monthly": costs.get(m.upper(), 0.0),
                     "est_monthly_savings": p["est_monthly_savings"], "reason": p["reason"], "since": None, "note": ""}
        else:  # open or lapsed: refresh the text, reopen if it is being charged again
            a.update(reason=p["reason"], est_monthly_savings=p["est_monthly_savings"], status="open")
    cutoff = (today - timedelta(days=LAPSE_DAYS)).isoformat()
    last: dict[str, str] = {}
    for t in analysis.spending(txns):
        if t["amount"] < 0:
            last[t["merchant_key"]] = max(last.get(t["merchant_key"], ""), t["date"])
    for a in by.values():
        if a["status"] == "open" and last.get(a["merchant"].upper(), "") < cutoff:
            a["status"] = "lapsed"  # no charges for 60 days: probably already stopped
    return sorted(by.values(), key=lambda a: (a["status"] != "open", -a.get("est_monthly_savings", 0)))


def realized(a: dict, txns: list[dict], today: date, unreliable: set[str] = frozenset()) -> dict:
    """Savings versus baseline over the full, reliable months after you acted."""
    if a["status"] not in {"cancelled", "reduced"} or not a.get("since"):
        return {"measured_months": 0, "monthly": 0.0, "total": 0.0}
    first = analysis.month_key(date.fromisoformat(a["since"]))
    cur = analysis.month_key(today)
    spend: dict[str, float] = {}
    for t in analysis.spending(txns):
        if t["merchant_key"] == a["merchant"].upper():
            m = analysis.month_key(analysis.d(t))
            spend[m] = spend.get(m, 0.0) - t["amount"]
    months = sorted({analysis.month_key(analysis.d(t)) for t in txns})
    measured = [m for m in months if first < m < cur and m not in unreliable]
    saved = [max(0.0, a.get("baseline_monthly", 0.0) - spend.get(m, 0.0)) for m in measured]
    return {"measured_months": len(measured), "monthly": round(sum(saved) / len(saved), 2) if saved else 0.0, "total": round(sum(saved), 2)}


def summarize(actions: list[dict], txns: list[dict], today: date, unreliable: set[str]) -> dict:
    rows = []
    for a in actions:
        r = realized(a, txns, today, unreliable)
        rows.append({**a, "realized_monthly": r["monthly"], "realized_total": r["total"], "measured_months": r["measured_months"]})
    return {
        "actions": rows,
        "potential_monthly": round(sum(a["est_monthly_savings"] for a in actions if a["status"] == "open"), 2),
        "achieved_monthly": round(sum(r["realized_monthly"] for r in rows), 2),
        "achieved_total": round(sum(r["realized_total"] for r in rows), 2),
    }


def mark(actions: list[dict], query: str, status: str, note: str, today: date) -> dict:
    if status not in STATUSES:
        raise ValueError(f"status must be one of {', '.join(STATUSES)}")
    hits = [a for a in actions if query.lower() in a["merchant"].lower()]
    if len(hits) != 1:
        raise ValueError(f"'{query}' matches {len(hits)} actions: " + ", ".join(a["merchant"] for a in hits or actions))
    a = hits[0]
    a.update(status=status, note=note or a.get("note", ""), since=today.isoformat() if status in {"cancelled", "reduced"} else a.get("since"))
    return a


def main() -> int:
    p = argparse.ArgumentParser(prog="tracker.actions")
    sub = p.add_subparsers(dest="cmd", required=True)
    m = sub.add_parser("mark", help="mark an action, e.g.: mark 'hulu' cancelled")
    m.add_argument("query")
    m.add_argument("status", choices=STATUSES)
    m.add_argument("--note", default="")
    sub.add_parser("list")
    args = p.parse_args()
    path = data_dir() / "actions.json"
    actions = store.load(path, [])
    if args.cmd == "list":
        for a in actions:
            print(f"{a['status']:<10} ${a['est_monthly_savings']:>7.2f}/mo  {a['merchant']}")
        return 0
    try:
        a = mark(actions, args.query, args.status, args.note, date.today())
    except ValueError as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    store.save(path, actions)
    print(f"{a['merchant']} -> {a['status']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
