"""Deterministic analytics: spending views, subscriptions, and statistical anomalies."""
from __future__ import annotations

import re
import statistics as st
from string import capwords
from collections import defaultdict
from datetime import date, timedelta

from . import reconcile
from .config import NON_SPENDING, REVIEW


def pretty(key: str) -> str:
    return capwords(key.lower())


def d(t: dict) -> date:
    return date.fromisoformat(t["date"])


def month_key(x: date) -> str:
    return x.strftime("%Y-%m")


def spending(txns: list[dict]) -> list[dict]:
    """Rows counted as spending; refunds (money in with a spending category) net against it."""
    return [t for t in txns if t["category"] not in NON_SPENDING and t.get("status") != "voided"]


def monthly_by_category(txns: list[dict]) -> dict[str, dict[str, float]]:
    out: dict[str, dict[str, float]] = defaultdict(lambda: defaultdict(float))
    for t in spending(txns):
        out[month_key(d(t))][t["category"]] -= t["amount"]
    return {m: dict(c) for m, c in sorted(out.items())}


def monthly_income(txns: list[dict]) -> dict[str, float]:
    out: dict[str, float] = defaultdict(float)
    for t in txns:
        if t["category"] == "Income":
            out[month_key(d(t))] += t["amount"]
    return dict(sorted(out.items()))


def top_merchants(txns: list[dict], today: date, days: int = 90, n: int = 15) -> list[dict]:
    since = today - timedelta(days=days)
    agg: dict[str, dict] = {}
    for t in spending(txns):
        if d(t) < since:
            continue
        a = agg.setdefault(t["merchant_key"], {"merchant": t["merchant_key"], "category": t["category"], "total": 0.0, "count": 0})
        a["total"] -= t["amount"]
        a["count"] += 1
    rows = sorted(agg.values(), key=lambda r: -r["total"])[:n]
    for r in rows:
        r["total"] = round(r["total"], 2)
    return rows


def subscriptions(txns: list[dict], today: date) -> list[dict]:
    """Merchants charged roughly monthly (or yearly) at a stable amount."""
    by: dict[str, list[dict]] = defaultdict(list)
    for t in spending(txns):
        if t["amount"] < 0:
            by[t["merchant_key"]].append(t)
    subs = []
    for key, rows in by.items():
        rows.sort(key=lambda t: t["date"])
        if len(rows) < 3:
            continue
        gaps = [(d(b) - d(a)).days for a, b in zip(rows, rows[1:])]
        amounts = [-t["amount"] for t in rows]
        med_gap, med_amt = st.median(gaps), st.median(amounts)
        if med_amt < 1:
            continue
        stable = sum(abs(a - med_amt) <= 0.1 * med_amt for a in amounts) / len(amounts) >= 0.6
        if not stable:
            continue
        if 26 <= med_gap <= 35:
            period, monthly = "monthly", -rows[-1]["amount"]
        elif 350 <= med_gap <= 380:
            period, monthly = "yearly", med_amt / 12
        else:
            continue
        last = rows[-1]
        if (today - d(last)).days > med_gap * 1.6:
            continue  # lapsed
        prev_amt = -rows[-2]["amount"]
        subs.append(
            {
                "merchant": key,
                "category": last["category"],
                "period": period,
                "amount": round(-last["amount"], 2),
                "monthly_cost": round(monthly, 2),
                "last_charge": last["date"],
                "price_change": round(-last["amount"] - prev_amt, 2),
            }
        )
    return sorted(subs, key=lambda s: -s["monthly_cost"])


def _severity(ratio: float, excess: float) -> str:
    if ratio >= 2.5 or excess >= 500:
        return "high"
    if ratio >= 1.75 or excess >= 200:
        return "medium"
    return "low"


def category_spikes(txns: list[dict], today: date, exclude: set[str] | frozenset = frozenset()) -> list[dict]:
    """Recent months whose category total is well above the category's typical month."""
    monthly = monthly_by_category(txns)
    months = list(monthly)
    cur = month_key(today)
    out = []
    first = min((d(t) for t in txns), default=today)
    if first.day > 3 and months and months[0] == month_key(first):
        months = months[1:]  # history starts mid-month; not a fair baseline
    cats = {c for m in monthly.values() for c in m}
    months = [m for m in months if m not in exclude]  # months with known data problems are neither baseline nor flagged
    for m in months[-3:]:
        others = [x for x in months if x != m and x != cur]
        if len(others) < 3:
            continue
        for c in cats:
            if c == REVIEW:
                continue  # an "unclassified" bucket has no meaningful baseline
            base_vals = [monthly[x].get(c, 0.0) for x in others[-6:]]
            base = st.median(base_vals)
            val = monthly[m].get(c, 0.0)
            if base < 20:
                continue
            ratio = val / base
            partial = m == cur
            threshold = 1.25 if partial else 1.5
            if ratio >= threshold and val - base >= 50:
                out.append(
                    {
                        "type": "category_spike",
                        "severity": _severity(ratio, val - base),
                        "date": today.isoformat() if partial else f"{m}-28",
                        "merchant": None,
                        "category": c,
                        "amount": round(val, 2),
                        "message": (
                            f"{c}: ${val:,.0f} in {m}{' so far' if partial else ''} vs typical ${base:,.0f}/month "
                            f"({ratio:.1f}x)"
                        ),
                    }
                )
    return out


def outlier_transactions(txns: list[dict], today: date, lookback_days: int = 45) -> list[dict]:
    spend = [t for t in spending(txns) if t["amount"] < 0 and t["category"] != REVIEW]
    by_cat: dict[str, list[float]] = defaultdict(list)
    by_merchant: dict[str, list[dict]] = defaultdict(list)
    for t in spend:
        by_cat[t["category"]].append(-t["amount"])
        by_merchant[t["merchant_key"]].append(t)
    since = today - timedelta(days=lookback_days)
    flagged: dict[str, list[tuple[dict, list[str]]]] = defaultdict(list)
    for t in spend:
        if d(t) < since:
            continue
        amt = -t["amount"]
        if amt < 40:
            continue
        reasons = []
        vals = by_cat[t["category"]]
        others = list(vals)
        others.remove(amt)
        cat_med = st.median(others) if others else 0.0
        if len(vals) >= 8:
            q = st.quantiles(vals, n=4)
            if amt > q[2] + 3 * (q[2] - q[0]):
                reasons.append(f"far above the usual {t['category']} purchase (median ${cat_med:,.0f})")
        hist = [-x["amount"] for x in by_merchant[t["merchant_key"]] if x["id"] != t["id"] and d(x) < d(t)]
        if len(hist) >= 3 and amt > 3 * st.median(hist):
            reasons.append(f"{amt / st.median(hist):.1f}x your usual charge here (${st.median(hist):,.0f})")
        if not hist and amt >= max(150, 2 * cat_med) and d(t) >= today - timedelta(days=30):
            reasons.append("first time at this merchant and a large amount")
        if reasons:
            flagged[t["merchant_key"]].append((t, reasons))
    out = []
    for key, items in flagged.items():
        items.sort(key=lambda x: x[0]["date"], reverse=True)
        t, reasons = items[0]
        total = sum(-x["amount"] for x, _ in items)
        cat_med = st.median([v for v in by_cat[t["category"]]])
        if len(items) == 1:
            msg = f"${-t['amount']:,.2f} at {pretty(key)}: " + "; ".join(reasons)
        else:
            msg = f"{len(items)} unusually large charges at {pretty(key)} totaling ${total:,.2f} (latest ${-t['amount']:,.2f}): " + reasons[0]
        out.append(
            {
                "type": "unusual_transaction",
                "severity": _severity(total / max(cat_med, 1) / len(items), total),
                "date": t["date"],
                "merchant": key,
                "category": t["category"],
                "amount": round(total, 2),
                "message": msg,
                "txn_id": t["id"],
            }
        )
    return out


def duplicate_charges(txns: list[dict], today: date, lookback_days: int = 45) -> list[dict]:
    out = []
    seen: dict[tuple, dict] = {}
    for t in sorted(spending(txns), key=lambda t: t["date"]):
        if t["amount"] >= -5 or t.get("status") == "pending":
            continue
        k = (t["merchant_key"], round(t["amount"], 2))
        prev = seen.get(k)
        if prev and (d(t) - d(prev)).days <= 2 and d(t) >= today - timedelta(days=lookback_days):
            out.append(
                {
                    "type": "possible_duplicate",
                    "severity": "medium",
                    "date": t["date"],
                    "merchant": t["merchant_key"],
                    "category": t["category"],
                    "amount": round(-t["amount"], 2),
                    "message": f"Possible duplicate: ${-t['amount']:,.2f} at {pretty(t['merchant_key'])} twice within 2 days",
                    "txn_id": t["id"],
                }
            )
        seen[k] = t
    return out


def fee_alerts(txns: list[dict], today: date, lookback_days: int = 45) -> list[dict]:
    return [
        {
            "type": "fee",
            "severity": "medium" if -t["amount"] >= 25 else "low",
            "date": t["date"],
            "merchant": t["merchant_key"],
            "category": t["category"],
            "amount": round(-t["amount"], 2),
            "message": f"Fee/interest: ${-t['amount']:,.2f} ({t['description'][:50]})",
            "txn_id": t["id"],
        }
        for t in txns
        if t["category"] == "Fees & Interest" and t["amount"] < 0 and d(t) >= today - timedelta(days=lookback_days)
    ]


def price_hikes(subs: list[dict]) -> list[dict]:
    return [
        {
            "type": "price_increase",
            "severity": "low",
            "date": s["last_charge"],
            "merchant": s["merchant"],
            "category": s["category"],
            "amount": s["amount"],
            "message": f"{pretty(s['merchant'])} subscription rose by ${s['price_change']:,.2f} to ${s['amount']:,.2f}",
        }
        for s in subs
        if s["price_change"] > 0.5 and s["price_change"] >= 0.05 * (s["amount"] - s["price_change"])
    ]


def detect(txns: list[dict], today: date, subs: list[dict], exclude: set[str] | frozenset = frozenset()) -> list[dict]:
    found = (
        category_spikes(txns, today, exclude)
        + outlier_transactions(txns, today)
        + duplicate_charges(txns, today)
        + fee_alerts(txns, today)
        + price_hikes(subs)
    )
    order = {"high": 0, "medium": 1, "low": 2}
    found.sort(key=lambda a: a["date"], reverse=True)
    return sorted(found, key=lambda a: order[a["severity"]])  # stable: newest first within severity


def needs_review(txns: list[dict]) -> list[dict]:
    agg: dict[str, dict] = {}
    for t in spending(txns):
        if t["category"] != REVIEW:
            continue
        a = agg.setdefault(t["merchant_key"], {"merchant": t["merchant_key"], "description": t["description"][:70], "count": 0, "total": 0.0, "last": t["date"]})
        a["count"] += 1
        a["total"] -= t["amount"]
        a["last"] = max(a["last"], t["date"])
    rows = sorted(agg.values(), key=lambda r: -r["total"])
    for r in rows:
        r["total"] = round(r["total"], 2)
    return rows


def data_gaps(txns: list[dict], known: list[dict] | None = None, min_days: int = 14) -> list[dict]:
    """Stretches with no transactions on an account that is normally active (likely missing bank data)."""
    by: dict[str, list[dict]] = defaultdict(list)
    for t in txns:
        by[t["account_id"]].append(t)
    out = []
    for rows in by.values():
        days = sorted({d(t) for t in rows})
        if len(rows) < 30 or len(days) < 10:
            continue
        gaps = [(b - a).days for a, b in zip(days, days[1:])]
        limit = max(min_days, 6 * st.median(gaps))
        for a, b, g in zip(days, days[1:], gaps):
            if g > limit:
                note = next((k.get("note", "known gap") for k in known or []
                             if k["account"] in rows[0]["account"] and k["from"] <= b.isoformat() and k["to"] >= a.isoformat()), None)
                out.append({"account": rows[0]["account"], "from": a.isoformat(), "to": b.isoformat(), "days": g, "known": note})
    return sorted(out, key=lambda x: x["from"], reverse=True)


_PAY_OUT = re.compile(r"payment to CRD (\d{4})", re.I)
_PAY_IN = re.compile(r"^PAYMENT FROM (?:CHK|SAV) (\d{4})", re.I)


def _match(items: list[dict], pool: list[dict], days: int = 5) -> list[dict]:
    """Items (negated amounts) with no partner in pool within `days`; each partner is used once."""
    pool = list(pool)
    missing = []
    for it in sorted(items, key=lambda x: x["date"]):
        hit = next((p for p in pool if abs(abs(p["amount"]) - abs(it["amount"])) < 0.01 and abs((d(p) - d(it)).days) <= days), None)
        if hit:
            pool.remove(hit)
        else:
            missing.append(it)
    return missing


def payment_crosscheck(txns: list[dict], accounts: list[dict], today: date) -> list[dict]:
    """Every checking payment to a card should show as a credit on that card, and vice versa."""
    last4 = {str(a.get("last_four")): a["id"] for a in accounts if a.get("last_four")}
    recent = today - timedelta(days=7)  # newest payments may not have posted on the other side yet
    findings = []
    for card_last4, card_id in last4.items():
        card = [t for t in txns if t["account_id"] == card_id]
        if not card:
            continue
        card_first = min(d(t) for t in card)
        credits = [t for t in card if t["amount"] > 0 and _PAY_IN.match(t["description"])]
        out_rows = [t for t in txns if t["amount"] < 0 and (m := _PAY_OUT.search(t["description"])) and m.group(1) == card_last4]
        for t in _match([t for t in out_rows if card_first + timedelta(days=5) <= d(t) <= recent], credits):
            findings.append({"kind": "payment", "date": t["date"], "account": card[0]["account"],
                             "message": f"${-t['amount']:,.2f} paid from checking on {t['date']} has no matching credit on the card (missing card data?)"})
        for t in credits:
            src = next((a for a in accounts if str(a.get("last_four")) == (_PAY_IN.match(t["description"]).group(1))), None)
            if not src:
                continue
            src_rows = [x for x in txns if x["account_id"] == src["id"]]
            if not src_rows or d(t) < min(d(x) for x in src_rows) + timedelta(days=5) or d(t) > recent:
                continue
            if _match([t], [x for x in src_rows if x["amount"] < 0 and _PAY_OUT.search(x["description"])]):
                findings.append({"kind": "payment", "date": t["date"], "account": card[0]["account"],
                                 "message": f"${t['amount']:,.2f} card payment on {t['date']} has no matching withdrawal in checking"})
    return sorted(findings, key=lambda f: f["date"], reverse=True)


def balance_check(txns: list[dict], accounts: list[dict], anchors: list[dict], tolerance: float = 1.0) -> list[dict]:
    """Latest statement balance + activity since closing should equal the bank's current balance."""
    findings = []
    for a in accounts:
        if a.get("type") != "credit" or a.get("ledger") is None:
            continue
        mine = [x for x in anchors if x["last4"] == str(a.get("last_four"))]
        if not mine:
            continue
        anchor = max(mine, key=lambda x: x["closing"])
        since = sum(t["amount"] for t in txns if t["account_id"] == a["id"] and t["date"] > anchor["closing"] and t.get("status") != "pending")  # bank balance excludes pending
        implied = round(anchor["balance"] - since, 2)
        diff = round(float(a["ledger"]) - implied, 2)
        if abs(diff) > tolerance:
            findings.append({"kind": "balance", "date": a.get("as_of") or "", "account": a["name"],
                             "message": (f"{a['name']} ••{a['last_four']}: bank balance ${float(a['ledger']):,.2f} vs ${implied:,.2f} implied by the "
                                         f"{anchor['closing']} statement plus later activity (off by ${diff:,.2f}); some transactions since then may be missing")})
    return findings


def integrity(txns, accounts, anchors, today: date, snapshots=None) -> list[dict]:
    return (payment_crosscheck(txns, accounts, today) + balance_check(txns, accounts, anchors)
            + reconcile.findings(txns, accounts, snapshots or [], today))
