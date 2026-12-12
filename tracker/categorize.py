"""Merchant normalization and LLM-backed categorization (cached per merchant)."""
from __future__ import annotations

import re

from . import llm
from .config import CATEGORIES, REVIEW, fallback_category

BATCH = 40

_NOISE = re.compile(
    r"\b(purchase|authorized|checkcard|check card|debit card|pos|recurring|payment|ach|web id|ppd|"
    r"card \d+|on \d{1,2}/\d{1,2}|sq \*|tst\*|sp \*|pp\*|paypal \*)\b",
    re.I,
)


_PROCESSOR_PREFIX = re.compile(r"^\s*(TST|SQ|SP|PP|LS|WL|CS|PY|DD|GG|FSP|SMP)\s*\*\s*", re.I)


def _clean(text: str) -> str:
    base = _NOISE.sub(" ", _PROCESSOR_PREFIX.sub("", text or ""))
    base = re.sub(r"[#*]\S*|\d{3,}|\b\d+\b", " ", base)  # store numbers, ids, dates
    base = re.sub(r"[^A-Za-z&' .-]", " ", base)
    return re.sub(r"\s+", " ", base).strip().upper()


def _squash(text: str) -> str:
    return re.sub(r"[^a-z0-9]", "", text.lower())


def counterparty_matches(description: str, counterparty: str | None) -> bool:
    """The bank's enriched merchant name is only trusted when the raw description starts with it."""
    if not counterparty:
        return False
    return _squash(_clean(description)).startswith(_squash(counterparty)) and bool(_squash(counterparty))


def merchant_key(description: str, counterparty: str | None) -> str:
    if counterparty and counterparty_matches(description, counterparty):
        base = counterparty.upper()
        base = re.sub(r"[^A-Z0-9&' .-]", " ", base)
        return re.sub(r"\s+", " ", base).strip()[:40] or "UNKNOWN"
    # CS*, SQ*, TST* etc. prefixes are payment processors; the merchant name follows
    return _clean(description)[:40] or "UNKNOWN"


def drop_settled_pending(txns: list[dict]) -> list[dict]:
    """Remove pending rows once their posted counterpart exists (explicit link, else same account/merchant/amount)."""
    from datetime import date

    linked = {t["pending_id"] for t in txns if t.get("pending_id")}
    posted: dict[tuple, list[date]] = {}
    for t in txns:
        if t.get("status") != "pending":
            posted.setdefault((t["account_id"], t["merchant_key"], round(t["amount"], 2)), []).append(date.fromisoformat(t["date"]))
    out = []
    for t in txns:
        if t.get("status") == "pending":
            if t["id"] in linked:
                continue
            d0 = date.fromisoformat(t["date"])
            if any(0 <= (d1 - d0).days <= 10 for d1 in posted.get((t["account_id"], t["merchant_key"], round(t["amount"], 2)), [])):
                continue
        out.append(t)
    return out


def rule_category(t: dict) -> str | None:
    """Deterministic shortcuts that beat the LLM."""
    typ = (t.get("type") or "").lower()
    if typ in {"transfer", "payment"}:
        return "Transfers"
    if typ == "fee":
        return "Fees & Interest"
    return None


def resolve(t: dict, cache: dict, overrides: dict) -> str:
    key = t["merchant_key"]
    if key in overrides:
        return overrides[key]
    rule = rule_category(t)
    if rule:
        return rule
    if key in cache:
        if cache[key] == REVIEW and not t.get("name_mismatch") and t.get("confidence") in ("HIGH", "VERY_HIGH"):
            fb = fallback_category(t.get("teller_category"))
            if fb != "Other":
                return fb
        return cache[key]
    if t.get("name_mismatch"):
        return REVIEW
    return fallback_category(t.get("teller_category"))


SYSTEM = (
    "You categorize personal bank transactions. Return JSON {\"categories\": {<key>: <category>}} "
    "covering every key given. Allowed categories: " + ", ".join(CATEGORIES) + ". "
    "Make your best judgment from the merchant name, the location in the description and your knowledge of real "
    "businesses: restaurants, cafes, bakeries, farms, markets, stores, pharmacies, parks, government sites, "
    "gyms and well-known chains can nearly always be categorized (e.g. COSTCO => Groceries, CVS => Health & Fitness, "
    "a farm or orchard => Groceries, PGPARKS => Entertainment). Answer \"Needs review\" ONLY when a reasonable person "
    "could not tell what was bought: a bare personal name, an opaque code/abbreviation, or a name that is genuinely "
    "ambiguous between very different categories. Never answer \"Needs review\" just to be safe. "
    "The bank hint can be wrong when it conflicts with the name (a restaurant 'Half Shell' tagged as gas); then trust the name. "
    "Rules: money IN from an employer/benefits/interest => Income; refunds => the merchant's spending category; "
    "moving money between the user's own accounts, credit card payments, Zelle/Venmo to self => Transfers; "
    "brokerage/retirement contributions => Investments; recurring streaming/app/membership charges => "
    "Subscriptions & Streaming; use Other only when truly unknown."
)


def categorize_new(txns: list[dict], cache: dict, overrides: dict) -> int:
    """Ask the LLM about merchant keys that are not cached yet. Returns number newly cached."""
    pending: dict[str, dict] = {}
    for t in txns:
        key = t["merchant_key"]
        if key in cache or key in overrides or rule_category(t):
            continue
        pending.setdefault(key, t)
    if not pending or not llm.available():
        return 0
    added = 0
    items = list(pending.items())
    for i in range(0, len(items), BATCH):
        chunk = items[i : i + BATCH]
        payload = [
            {
                "key": k,
                "example_description": t["description"][:80],
                "bank_category_hint": None if t.get("name_mismatch") else t.get("teller_category"),
                "type": t.get("type"),
                "direction": "in" if t["amount"] > 0 else "out",
                "example_amount": abs(round(t["amount"], 2)),
            }
            for k, t in chunk
        ]
        try:
            result = llm.chat_json(SYSTEM, "Categorize:\n" + _dumps(payload)).get("categories", {})
        except llm.LLMUnavailable as e:
            print(f"[categorize] LLM unavailable, using fallbacks: {e}")
            break
        for k, _ in chunk:
            cat = result.get(k)
            if cat in CATEGORIES:
                cache[k] = cat
                added += 1
    return added


def _dumps(obj) -> str:
    import json

    return json.dumps(obj, ensure_ascii=False)


def apply(txns: list[dict], cache: dict, overrides: dict) -> list[dict]:
    for t in txns:
        t["merchant_key"] = merchant_key(t["description"], t.get("counterparty"))
        t["name_mismatch"] = bool(t.get("counterparty")) and not counterparty_matches(t["description"], t["counterparty"])
    txns = drop_settled_pending(txns)
    categorize_new(txns, cache, overrides)
    for t in txns:
        t["category"] = resolve(t, cache, overrides)
    return txns
