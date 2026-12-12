"""LLM review: interprets precomputed facts. Code owns every number; the model owns judgment and wording."""
from __future__ import annotations

import json
from datetime import date

from . import habits as habits_mod, llm

SYSTEM = (
    "You are a pragmatic personal-finance analyst reviewing one person's spending. You receive FACTS computed by code. "
    "Interpret them; never compute or invent numbers. Rules: "
    "(1) Every dollar figure you write must be copied from the facts. "
    "(2) Merchant names must be copied exactly from the facts; never rename a merchant or guess its identity. "
    "(3) Ignore months listed under unreliable_months; the data for them is incomplete. "
    "(4) Trips and one-offs are not habits: mention them separately and do not suggest cutting them as a recurring saving. "
    "(5) Focus on discretionary spending that is high, rising, frequent, or low-value (many visits, big monthly_cost), "
    "overlapping or price-creeping subscriptions, and fixed costs that rose. Be concrete: visits per month and average ticket. "
    "(5b) Merchants in already_decided_do_not_repropose were reviewed by the user (cancelled, reduced or kept); never list them in unnecessary. "
    "(5c) deliberate_habits are things the user does on purpose (e.g. a weekday lunch out). They stay in the numbers, but never suggest cutting, reducing or replacing them, and do not frame them as a problem; when a category is high because of them, say so neutrally. "
    "(6) Do not judge categories named 'Needs review' or 'Other'. "
    "Return JSON with keys: "
    "summary (2-4 sentences: overall level, discretionary share, direction of travel), "
    "unnecessary (up to 8 objects {merchant, reason, est_monthly_savings}; est_monthly_savings must not exceed that merchant's monthly_cost in the facts), "
    "category_notes (up to 6 objects {category, note}; use typical_month, trend and trend_pct), "
    "tips (up to 5 short actionable suggestions)."
)


def build_context(facts: dict, anomalies: list[dict], today: date, decided: list[dict] | None = None, habits: list[dict] | None = None) -> dict:
    bad = set(facts["unreliable_months"])
    return {
        "today": today.isoformat(),
        "already_decided_do_not_repropose": decided or [],
        "deliberate_habits": [{"merchant": h["merchant"], "note": h.get("note", "")} for h in habits or []],
        "data_quality": {"unreliable_months": facts["unreliable_months"], "reliable_months_used": facts["reliable_months_used"]},
        "typical_month": facts["run_rate"],
        "categories": facts["categories"],
        "trips": facts["trips"],
        "one_offs": facts["one_offs"][:10],
        "subscriptions": facts["subscriptions"],
        "recent_flags": [{k: a[k] for k in ("type", "severity", "message")} for a in anomalies if a["date"][:7] not in bad][:12],
    }


def monthly_costs(facts: dict) -> dict[str, float]:
    costs: dict[str, float] = {}
    for c in facts["categories"]:
        if c["category"] == "Fees & Interest":
            continue  # bank fees are not merchants you can cancel
        for m in c.get("top_merchants", []):
            costs[m["merchant"].upper()] = max(costs.get(m["merchant"].upper(), 0.0), m["monthly_cost"])
    for s in facts["subscriptions"]:
        costs[s["merchant"].upper()] = max(costs.get(s["merchant"].upper(), 0.0), s["monthly_cost"])
    return costs


def validate(out: dict, facts: dict) -> dict:
    """Drop anything the facts cannot support: unknown merchants, savings above real cost, unknown categories."""
    costs = monthly_costs(facts)
    cats = {c["category"] for c in facts["categories"]}
    unnecessary = []
    for u in out.get("unnecessary", []):
        if not isinstance(u, dict):
            continue
        key = str(u.get("merchant", "")).upper().strip()
        if key not in costs:
            continue
        try:
            save = min(float(u.get("est_monthly_savings") or 0), costs[key])
        except (TypeError, ValueError):
            save = 0.0
        unnecessary.append({"merchant": key, "reason": str(u.get("reason", "")), "est_monthly_savings": round(save, 2)})
    notes = [{"category": n["category"], "note": str(n.get("note", ""))}
             for n in out.get("category_notes", []) if isinstance(n, dict) and n.get("category") in cats]
    return {
        "summary": str(out.get("summary", "")),
        "unnecessary": unnecessary[:8],
        "category_notes": notes[:6],
        "tips": [str(x) for x in out.get("tips", [])][:5],
    }


def review(facts: dict, today: date, anomalies: list[dict], decided: list[dict] | None = None, habits: list[dict] | None = None) -> dict:
    if not llm.available() or not facts["categories"]:
        return {}
    try:
        out = llm.chat_json(SYSTEM, "FACTS:\n" + json.dumps(build_context(facts, anomalies, today, decided, habits), ensure_ascii=False))
    except llm.LLMUnavailable as e:
        print(f"[insights] LLM unavailable: {e}")
        return {}
    res = validate(out, facts)
    blocked = {d["merchant"].upper() for d in decided or []}
    res["unnecessary"] = [u for u in res["unnecessary"] if u["merchant"] not in blocked and not habits_mod.match(u["merchant"], habits or [])]  # enforced in code, not just the prompt
    res["generated"] = today.isoformat()
    return res
