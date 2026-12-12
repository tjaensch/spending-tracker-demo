"""Deterministic spending facts. Code computes every number; the AI only interprets them.

Months that are not trustworthy (bank-feed gaps, incomplete history, failed cross-checks) are excluded from all
baselines. Trips (foreign-transaction-fee windows) and one-off purchases are separated from habitual spending.
"""
from __future__ import annotations

import statistics as st
from collections import defaultdict
from datetime import date, timedelta

from . import analysis, habits as habits_mod
from .config import tier

ONE_OFF_MIN = 250.0
TRIP_JOIN_DAYS = 4


def _month_add(m: str, n: int) -> str:
    y, mo = int(m[:4]), int(m[5:])
    k = y * 12 + mo - 1 + n
    return f"{k // 12:04d}-{k % 12 + 1:02d}"


def _months_between(a: date, b: date) -> list[str]:
    out, m = [], analysis.month_key(a)
    while m <= analysis.month_key(b):
        out.append(m)
        m = _month_add(m, 1)
    return out


def unreliable_months(txns: list[dict], gaps: list[dict], integrity: list[dict], today: date) -> dict[str, str]:
    """month -> reason. First reason found wins."""
    bad: dict[str, str] = {}
    by_acct: dict[str, list[date]] = defaultdict(list)
    for t in txns:
        by_acct[t["account_id"]].append(analysis.d(t))
    firsts = [min(v) for v in by_acct.values() if len(v) >= 30]
    if firsts:
        start = max(firsts)
        for m in _months_between(min(analysis.d(t) for t in txns), start):
            if m < analysis.month_key(start) or start.day > 3:
                bad.setdefault(m, f"bank history for every account only starts {start.isoformat()}")
    for g in gaps:
        for m in _months_between(date.fromisoformat(g["from"]), date.fromisoformat(g["to"])):
            bad.setdefault(m, f"no card data {g['from']} → {g['to']}" + (" (known gap)" if g.get("known") else ""))
    for f in integrity:
        if f["kind"] == "payment":
            bad.setdefault(f["date"][:7], "a card payment has no matching charge history (missing card data)")
    return bad


def trip_windows(txns: list[dict]) -> list[tuple[date, date]]:
    days = sorted({analysis.d(t) for t in txns if "FOREIGN TRANSACTION FEE" in t["description"].upper()})
    wins: list[list[date]] = []
    for x in days:
        if wins and (x - wins[-1][1]).days <= TRIP_JOIN_DAYS:
            wins[-1][1] = x
        else:
            wins.append([x, x])
    return [(a - timedelta(days=1), b + timedelta(days=1)) for a, b in wins]


def one_off_ids(txns: list[dict]) -> set[str]:
    count: dict[str, int] = defaultdict(int)
    for t in analysis.spending(txns):
        if t["amount"] < 0:
            count[t["merchant_key"]] += 1
    return {t["id"] for t in analysis.spending(txns)
            if -t["amount"] >= ONE_OFF_MIN and count[t["merchant_key"]] <= 2 and tier(t["category"]) != "fixed"}


def _trend(vals: list[float]) -> tuple[str | None, float | None]:
    if len(vals) < 6:
        return None, None
    recent, prior = sum(vals[-3:]) / 3, sum(vals[-6:-3]) / 3
    if prior < 20:
        return None, None
    pct = round((recent - prior) / prior * 100)
    return ("rising" if pct > 15 else "falling" if pct < -15 else "flat"), pct


def compute(txns: list[dict], subs: list[dict], gaps: list[dict], integrity: list[dict], today: date, habits: list[dict] | None = None) -> dict:
    cur = analysis.month_key(today)
    bad = unreliable_months(txns, gaps, integrity, today)
    trips = trip_windows(txns)
    oneoffs = one_off_ids(txns)

    def in_trip(t: dict) -> bool:
        return any(a <= analysis.d(t) <= b for a, b in trips) and tier(t["category"]) != "fixed"

    spend = analysis.spending(txns)
    first_month = analysis.month_key(min((analysis.d(t) for t in txns), default=today))
    months = [m for m in _months_between(date.fromisoformat(first_month + "-01"), today) if m != cur]
    good = [m for m in months if m not in bad][-12:]

    normal: dict[str, dict[str, float]] = defaultdict(lambda: defaultdict(float))
    for t in spend:
        m = analysis.month_key(analysis.d(t))
        if m in good and t["id"] not in oneoffs and not in_trip(t):
            normal[t["category"]][m] -= t["amount"]
    all_by_month: dict[str, dict[str, float]] = defaultdict(lambda: defaultdict(float))
    for t in spend:
        all_by_month[analysis.month_key(analysis.d(t))][t["category"]] -= t["amount"]

    cats = []
    for c, per in normal.items():
        series = [round(per.get(m, 0.0), 2) for m in good]
        if len(good) < 3 or sum(series) <= 0:
            continue
        typical = round(st.median(series), 2)
        last = next((m for m in reversed(months) if m not in bad), None)
        trend, pct = _trend(series)
        cats.append({
            "category": c, "tier": tier(c), "typical_month": typical,
            "last_reliable_month": last, "last_reliable_amount": round(all_by_month[last].get(c, 0.0), 2) if last else None,
            "trend": trend, "trend_pct": pct, "months_used": len(good),
        })

    # Habits: per-merchant visits and ticket sizes over the reliable window (normal spending only)
    window = set(good[-6:])
    hab: dict[str, dict[str, dict]] = defaultdict(dict)
    for t in spend:
        if t["amount"] >= 0 or analysis.month_key(analysis.d(t)) not in window or t["id"] in oneoffs or in_trip(t):
            continue
        h = hab[t["category"]].setdefault(t["merchant_key"], {"merchant": t["merchant_key"], "visits": 0, "total": 0.0})
        h["visits"] += 1
        h["total"] += -t["amount"]
    n = max(len(window), 1)
    cat_by_name = {c["category"]: c for c in cats}
    for c, merchants in hab.items():
        if c not in cat_by_name:
            continue
        rows = sorted(merchants.values(), key=lambda r: -r["total"])[:5]
        cat_by_name[c]["top_merchants"] = [
            {"merchant": r["merchant"], "visits_per_month": round(r["visits"] / n, 1),
             "avg_ticket": round(r["total"] / r["visits"], 2), "monthly_cost": round(r["total"] / n, 2),
             "deliberate": habits_mod.match(r["merchant"], habits or [])}
            for r in rows]
        cat_by_name[c]["visits_per_month"] = round(sum(r["visits"] for r in merchants.values()) / n, 1)
        cat_by_name[c]["avg_ticket"] = round(sum(r["total"] for r in merchants.values()) / max(sum(r["visits"] for r in merchants.values()), 1), 2)
    cats.sort(key=lambda c: -c["typical_month"])

    tiers = {"fixed": 0.0, "essential": 0.0, "discretionary": 0.0, "unclassified": 0.0}
    for c in cats:
        tiers[c["tier"]] += c["typical_month"]
    total = sum(tiers.values())
    run_rate = {"typical_monthly_spend": round(total, 2), "months_used": len(good),
                **{k: round(v, 2) for k, v in tiers.items()},
                "discretionary_share_pct": round(tiers["discretionary"] / total * 100) if total else None}

    trip_rows = [{"from": a.isoformat(), "to": b.isoformat(),
                  "spend": round(-sum(t["amount"] for t in spend if a <= analysis.d(t) <= b and t["amount"] < 0 and tier(t["category"]) != "fixed"), 2)}
                 for a, b in trips]
    one_rows = sorted(({"date": t["date"], "merchant": t["merchant_key"], "category": t["category"], "amount": round(-t["amount"], 2)}
                       for t in spend if t["id"] in oneoffs), key=lambda r: r["date"], reverse=True)[:15]
    return {
        "unreliable_months": dict(sorted(bad.items())), "reliable_months_used": good,
        "run_rate": run_rate, "categories": cats, "trips": trip_rows, "one_offs": one_rows,
        "subscriptions": subs[:25],
    }
