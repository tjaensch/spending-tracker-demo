"""Automatic balance reconciliation: the bank's balance change between two daily snapshots must equal the posted
transactions in between. A persistent difference means the feed dropped (or invented) transactions.

Snapshots accumulate in data/balances.json, one per account per day. Because the bank posts around our snapshot time,
each window is tried with both boundary conventions, and a difference is only reported when the *next* window does not
cancel it (timing noise reverses itself a day later; missing data does not). Findings are recomputed from current
transactions on every run, so a later Plaid backfill clears them automatically.
"""
from __future__ import annotations

from datetime import date, timedelta

TOLERANCE = 0.50
LOOKBACK_DAYS = 45
KEEP_DAYS = 400


def record(snapshots: list[dict], accounts: list[dict]) -> list[dict]:
    """Add today's balances (latest per account and day wins). CSV-imported accounts are skipped."""
    by = {(s["account_id"], s["date"]): s for s in snapshots}
    for a in accounts:
        if a.get("ledger") is None or not a.get("as_of") or str(a["id"]).startswith("csv_"):
            continue
        by[(a["id"], a["as_of"])] = {"account_id": a["id"], "date": a["as_of"], "ledger": round(float(a["ledger"]), 2)}
    cutoff = (date.today() - timedelta(days=KEEP_DAYS)).isoformat()
    return sorted((s for s in by.values() if s["date"] >= cutoff), key=lambda s: (s["account_id"], s["date"]))


def _flow(txns: list[dict], lo: str, hi: str, lo_incl: bool, hi_incl: bool) -> float:
    return sum(t["amount"] for t in txns
               if t.get("status") != "pending" and (t["date"] >= lo if lo_incl else t["date"] > lo) and (t["date"] <= hi if hi_incl else t["date"] < hi))


def _residual(a: dict, txns: list[dict], s1: dict, s2: dict) -> tuple[float, float]:
    """(residual, expected change) using whichever boundary convention fits better."""
    sign = -1.0 if a.get("type") == "credit" else 1.0  # a card balance is what you owe: charges raise it
    actual = s2["ledger"] - s1["ledger"]
    best = None
    for lo_incl, hi_incl in ((True, False), (False, True)):
        expected = sign * _flow(txns, s1["date"], s2["date"], lo_incl, hi_incl)
        r = round(actual - expected, 2)
        if best is None or abs(r) < abs(best[0]):
            best = (r, expected)
    return best


def findings(txns: list[dict], accounts: list[dict], snapshots: list[dict], today: date) -> list[dict]:
    out = []
    since = (today - timedelta(days=LOOKBACK_DAYS)).isoformat()
    for a in accounts:
        mine = sorted((s for s in snapshots if s["account_id"] == a["id"]), key=lambda s: s["date"])
        rows = [t for t in txns if t["account_id"] == a["id"]]
        pairs = [(x, y, *_residual(a, rows, x, y)) for x, y in zip(mine, mine[1:]) if y["date"] >= since]
        for i, (x, y, r, expected) in enumerate(pairs[:-1]):  # the newest window waits for the next snapshot to confirm
            nxt = pairs[i + 1][2]
            if abs(r) > TOLERANCE and abs(r + nxt) > TOLERANCE:
                out.append({"kind": "reconcile", "date": y["date"], "account": a.get("name"),
                            "message": (f"{a.get('name')} ••{a.get('last_four')}: balance changed ${y['ledger'] - x['ledger']:+,.2f} between {x['date']} and "
                                        f"{y['date']} but transactions explain ${expected:+,.2f} (off by ${r:+,.2f}); transactions may be missing")})
    return sorted(out, key=lambda f: f["date"], reverse=True)
