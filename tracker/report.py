"""Build the dashboard view-model and render Markdown + HTML reports."""
from __future__ import annotations

import calendar
import json
from collections import defaultdict
from datetime import date, timedelta
from pathlib import Path

from . import analysis, pace
from .config import ROOT

TEMPLATE = ROOT / "templates" / "dashboard.html"


def _prev_month(x: date) -> date:
    return (x.replace(day=1) - timedelta(days=1)).replace(day=1)


def _cumulative(txns: list[dict], first: date, days: int, upto: int) -> list[float | None]:
    per_day = [0.0] * days
    for t in analysis.spending(txns):
        td = analysis.d(t)
        if td.year == first.year and td.month == first.month:
            per_day[td.day - 1] -= t["amount"]
    out, run = [], 0.0
    for i in range(days):
        run += per_day[i]
        out.append(round(run, 2) if i < upto else None)
    return out


def build_view(txns, accounts, anomalies, subs, insights, today: date, known_gaps=None, integrity=None, fx=None, action_view=None, pace_info=None) -> dict:
    monthly = analysis.monthly_by_category(txns)
    income = analysis.monthly_income(txns)
    cur, prev = analysis.month_key(today), analysis.month_key(_prev_month(today))
    totals = {m: round(sum(c.values()), 2) for m, c in monthly.items()}

    months = sorted(monthly)[-12:]
    cat_totals: dict[str, float] = defaultdict(float)
    for m in months:
        for c, v in monthly[m].items():
            cat_totals[c] += v
    cats = [c for c, _ in sorted(cat_totals.items(), key=lambda kv: -kv[1]) if cat_totals[c] > 0]

    bad = set((fx or {}).get("unreliable_months", {}))
    full_months = [m for m in sorted(monthly) if m != cur and m not in bad][-3:]
    avg3 = round(sum(totals[m] for m in full_months) / len(full_months), 2) if full_months else 0.0

    pm_first = _prev_month(today)
    pm_days = calendar.monthrange(pm_first.year, pm_first.month)[1]
    cm_days = calendar.monthrange(today.year, today.month)[1]
    last_month_to_date = sum(
        -t["amount"]
        for t in analysis.spending(txns)
        if analysis.month_key(analysis.d(t)) == prev and analysis.d(t).day <= today.day
    )

    since = today - timedelta(days=120)
    recent = sorted((t for t in txns if analysis.d(t) >= since), key=lambda t: t["date"], reverse=True)

    return {
        "generated": today.isoformat(),
        "kpis": {
            "month": cur,
            "spend_mtd": totals.get(cur, 0.0),
            "spend_last_month": totals.get(prev, 0.0),
            "last_month_to_date": round(last_month_to_date, 2),
            "avg_3mo": avg3,
            "income_mtd": round(income.get(cur, 0.0), 2),
            "income_last_month": round(income.get(prev, 0.0), 2),
        },
        "months": months,
        "categories": cats,
        "series": {c: [round(monthly[m].get(c, 0.0), 2) for m in months] for c in cats},
        "totals": {m: totals[m] for m in months},
        "income": {m: round(income.get(m, 0.0), 2) for m in months},
        "current_categories": {c: round(v, 2) for c, v in sorted(monthly.get(cur, {}).items(), key=lambda kv: -kv[1]) if v > 0},
        "cumulative": {
            "days": max(pm_days, cm_days),
            "this_month": _cumulative(txns, today.replace(day=1), cm_days, today.day),
            "last_month": _cumulative(txns, pm_first, pm_days, pm_days),
        },
        "top_merchants": analysis.top_merchants(txns, today),
        "subscriptions": subs,
        "anomalies": anomalies,
        "needs_review": analysis.needs_review(txns),
        "data_gaps": analysis.data_gaps(txns, known_gaps),
        "integrity": integrity or [],
        "pace": pace_info,
        "action_view": action_view or {"actions": [], "potential_monthly": 0, "achieved_monthly": 0, "achieved_total": 0},
        "profile": {
            "run_rate": (fx or {}).get("run_rate"), "categories": (fx or {}).get("categories", []),
            "unreliable_months": (fx or {}).get("unreliable_months", {}), "trips": (fx or {}).get("trips", []),
            "one_offs": (fx or {}).get("one_offs", []),
        },
        "insights": insights,
        "accounts": accounts,
        "transactions": [
            {
                "date": t["date"],
                "merchant": analysis.pretty(t["merchant_key"]),
                "category": t["category"],
                "amount": t["amount"],
                "account": t["account"],
                "status": t.get("status"),
            }
            for t in recent
        ],
    }


def render_html(view: dict, path: Path) -> None:
    data = json.dumps(view, ensure_ascii=False).replace("<", "\\u003c")
    path.parent.mkdir(parents=True, exist_ok=True)
    # Chart.js is inlined so the file is self-contained (no external requests, works offline).
    chartjs = (TEMPLATE.parent / "chart.umd.js").read_text().replace("</script", "<\\/script")
    html = TEMPLATE.read_text().replace("/*__CHARTJS__*/", chartjs, 1).replace("__DATA__", data, 1)
    path.write_text(html)


def _table(headers: list[str], rows: list[list[str]]) -> str:
    if not rows:
        return "_None._\n"
    lines = ["| " + " | ".join(headers) + " |", "|" + "|".join("---" for _ in headers) + "|"]
    lines += ["| " + " | ".join(str(c).replace("|", "/") for c in r) + " |" for r in rows]
    return "\n".join(lines) + "\n"


def _usd(x: float) -> str:
    return f"${x:,.0f}" if abs(x) >= 100 else f"${x:,.2f}"


def render_markdown(view: dict) -> str:
    k = view["kpis"]
    delta = k["spend_mtd"] - k["last_month_to_date"]
    sev = {"high": "🔴", "medium": "🟠", "low": "🟡"}
    md = [
        f"# Spending report — {view['generated']}",
        "",
        "_Dashboard (charts): download the `dashboard` artifact from the latest **Weekly refresh** run._",
        "",
        _table(
            ["This month so far", "Same point last month", "Last month total", "3-mo average", "Income MTD"],
            [[_usd(k["spend_mtd"]), f"{_usd(k['last_month_to_date'])} ({'+' if delta >= 0 else '-'}{_usd(abs(delta))})",
              _usd(k["spend_last_month"]), _usd(k["avg_3mo"]), _usd(k["income_mtd"])]],
        ),
    ]
    ins = view.get("insights") or {}
    if ins.get("summary"):
        md += ["## AI summary", "", ins["summary"], ""]
        if ins.get("tips"):
            md += [f"- {t}" for t in ins["tips"]] + [""]
    open_gaps = [g for g in view["data_gaps"] if not g["known"]]
    known = [g for g in view["data_gaps"] if g["known"]]
    if open_gaps:
        md += ["## ⚠️ Possible missing bank data", "",
               "No transactions were received for these stretches, so spending in those months may be understated.", "",
               _table(["Account", "From", "To", "Days"], [[g["account"], g["from"], g["to"], g["days"]] for g in open_gaps])]
    if view["integrity"]:
        md += ["## ⚠️ Data integrity checks", "", "Independent cross-checks disagree with the bank feed:", "",
               *[f"- {f['message']}" for f in view["integrity"][:25]], ""]
    else:
        md += ["_Data integrity checks passed (card payments match checking; card balance reconciles)._", ""]
    if known:
        md += ["_Known gaps (not counted as missing): " + "; ".join(f"{g['account']} {g['from']} → {g['to']} ({g['known']})" for g in known) + "_", ""]
    md += ["## Spending by category (this month)", ""]
    cc = view["current_categories"]
    if cc:
        md += ["```mermaid", "pie showData", *[f'    "{c}" : {v}' for c, v in cc.items()], "```", ""]
    md += [_table(["Category", "Amount"], [[c, _usd(v)] for c, v in cc.items()])]
    md += ["## Monthly totals", "", _table(
        ["Month", "Spending", "Income"],
        [[m, _usd(view["totals"][m]), _usd(view["income"].get(m, 0))] for m in reversed(view["months"])],
    )]
    if view.get("pace"):
        md += ["## Month so far", "", pace.sentence(view["pace"]), ""]
    pr = view["profile"]
    if pr["run_rate"]:
        rr = pr["run_rate"]
        md += ["## Spending profile", "",
               f"Typical month **{_usd(rr['typical_monthly_spend'])}** (median of {rr['months_used']} reliable months, trips and one-offs excluded): "
               f"fixed {_usd(rr['fixed'])}, essential {_usd(rr['essential'])}, discretionary {_usd(rr['discretionary'])} "
               f"({rr['discretionary_share_pct']}% discretionary).", "",
               _table(["Category", "Type", "Typical / month", "Trend", "Visits / month", "Avg ticket"],
                      [[c["category"], c["tier"], _usd(c["typical_month"]),
                        f"{c['trend']} ({c['trend_pct']:+d}%)" if c["trend"] else "n/a",
                        c.get("visits_per_month", ""), _usd(c["avg_ticket"]) if c.get("avg_ticket") else ""] for c in pr["categories"]]),
               "_Excluded from baselines (unreliable data): " + (", ".join(f"{m}" for m in pr["unreliable_months"]) or "none") + "_", ""]
        if pr["trips"]:
            md += ["_Trips (foreign-fee windows, not counted as habits): " + "; ".join(f"{t['from']} → {t['to']} {_usd(t['spend'])}" for t in pr["trips"]) + "_", ""]
    md += ["## Unusual or high spending", "", _table(
        ["", "Date", "What", "Category", "Amount"],
        [[sev[a["severity"]], a["date"], a["message"], a["category"], _usd(a["amount"])] for a in view["anomalies"][:25]],
    )]
    av = view["action_view"]
    if av["actions"]:
        md += ["## Action list", "",
               f"Open potential: **{_usd(av['potential_monthly'])}/month**. Achieved so far: **{_usd(av['achieved_monthly'])}/month** "
               f"({_usd(av['achieved_total'])} total).", "",
               "Mark one: Actions → *Weekly refresh* → *Run workflow* → fill in `action` (part of the merchant name) and `status` "
               "(cancelled / reduced / kept).", "",
               _table(["Merchant", "Status", "Est. saving / month", "Realized / month", "Why"],
                      [[analysis.pretty(a["merchant"]), a["status"], _usd(a["est_monthly_savings"]),
                        (_usd(a["realized_monthly"]) if a["measured_months"] else ("measuring" if a["status"] in ("cancelled", "reduced") else "")),
                        a["reason"]] for a in av["actions"]])]
    if ins.get("category_notes"):
        md += ["## Category notes (AI)", "", _table(
            ["Category", "Note"], [[n.get("category", ""), n.get("note", "")] for n in ins["category_notes"]]
        )]
    md += ["## Needs review (could not be classified with certainty)", "",
           "Assign a category by adding `\"MERCHANT\": \"Category\"` to `data/overrides.json`.", "", _table(
        ["Merchant", "Bank description", "Charges", "Total", "Last"],
        [[analysis.pretty(r["merchant"]), r["description"], r["count"], _usd(r["total"]), r["last"]] for r in view["needs_review"]],
    )]
    md += ["## Subscriptions & recurring charges", "", _table(
        ["Merchant", "Category", "Cadence", "Last charge", "Per month"],
        [[analysis.pretty(s["merchant"]), s["category"], s["period"], f"{s['last_charge']} ({_usd(s['amount'])})", _usd(s["monthly_cost"])] for s in view["subscriptions"]],
    )]
    md += ["## Top merchants (90 days)", "", _table(
        ["Merchant", "Category", "Visits", "Total"],
        [[analysis.pretty(m["merchant"]), m["category"], m["count"], _usd(m["total"])] for m in view["top_merchants"]],
    )]
    return "\n".join(md) + "\n"
