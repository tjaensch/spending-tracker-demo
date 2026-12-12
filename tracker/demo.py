"""Fully synthetic bank data (a fictional person at a fictional bank) for trying the tracker without a bank connection.

Everything here is invented and deterministic. The AI review is a scripted stand-in (see FIXTURES) so the demo runs
offline; in a real run the categories and the review come from your Copilot subscription.
"""
from __future__ import annotations

import random
from datetime import date, timedelta
from pathlib import Path

from . import categorize, store

DEMO_TODAY = date(2026, 12, 18)  # a Friday after both December paychecks, so month-to-date income covers the month's bills
START = date(2026, 1, 1)
TRIP = (date(2026, 9, 12), date(2026, 9, 21))  # Lisbon

BANK = "Maple Federal Bank"
SUBS = [  # (day of month, description, counterparty, amount(date) -> float, category, first, last)
    (3, "NETFLIX.COM", "Netflix", lambda d: 15.49 if d < date(2026, 10, 1) else 17.99, "Subscriptions & Streaming", None, None),
    (3, "SPOTIFY USA", "Spotify", lambda d: 11.99, "Subscriptions & Streaming", None, None),
    (3, "HULU 877-8244858", "Hulu", lambda d: 17.99, "Subscriptions & Streaming", None, date(2026, 8, 3)),
    (9, "DISNEYPLUS", "Disney Plus", lambda d: 13.99, "Subscriptions & Streaming", None, None),
    (14, "MAX.COM", "Max", lambda d: 16.99, "Subscriptions & Streaming", None, None),
    (17, "NYTIMES DIGITAL", "New York Times", lambda d: 25.00, "Subscriptions & Streaming", None, None),
    (11, "APPLE.COM/BILL", "Apple", lambda d: 2.99, "Electronics & Software", None, None),
    (3, "PLANET FITNESS #1234", "Planet Fitness", lambda d: 24.99, "Health & Fitness", None, None),
]

FIXTURES = {
    "overrides": {"BRIGHT STEPS ACADEMY": "Childcare"},
    "habits": [{"added": "2026-06-05", "merchant": "CORNER DELI & CAFE", "note": "weekday lunch near the office"}],
    "actions": [
        {"merchant": "HULU", "status": "cancelled", "created": "2026-08-01", "since": "2026-08-05", "baseline_monthly": 17.99,
         "est_monthly_savings": 17.99, "reason": "Overlaps Netflix, Disney Plus and Max.", "note": "cancelled, still have Netflix"},
        {"merchant": "PLANET FITNESS", "status": "kept", "created": "2026-08-01", "since": None, "baseline_monthly": 24.99,
         "est_monthly_savings": 24.99, "reason": "Visits are not visible in bank data.", "note": "goes three times a week"},
    ],
}


BEST_BUY, DUPLICATE = 279.99, 48.20

# Share of "normal" discretionary activity per month: lean January, summer outings, holiday season.
LEVEL = {1: 0.8, 2: 0.9, 3: 1.0, 4: 1.1, 5: 1.15, 6: 1.0, 7: 1.3, 8: 0.9, 9: 0.9, 10: 0.85, 11: 1.25, 12: 1.0}

# Irregular purchases that make some months visibly heavier than others.
ONE_OFFS = [
    (date(2026, 2, 14), "THE CAPITAL GRILLE", 186.40, "Dining & Coffee", None, "dining"),
    (date(2026, 2, 22), "MIDAS AUTO SERVICE", 642.18, "Transportation & Fuel", "Midas", "transport"),
    (date(2026, 3, 14), "TURBOTAX ONLINE", 89.99, "Taxes", "TurboTax", "tax"),
    (date(2026, 4, 17), "IRS USATAXPYMT", 812.00, "Taxes", None, "tax"),
    (date(2026, 5, 9), "HOME DEPOT #6821", 318.55, "Home & Garden", "Home Depot", "home"),
    (date(2026, 5, 23), "AIRBNB * HM4XQ2", 468.00, "Travel", "Airbnb", "accommodation"),
    (date(2026, 6, 13), "AQUA DENTAL ASSOCIATES", 285.00, "Health & Fitness", None, "health"),
    (date(2026, 7, 3), "IKEA US 0412", 524.30, "Home & Garden", "Ikea", "home"),
    (date(2026, 10, 17), "APPLE STORE R123", 199.00, "Electronics & Software", "Apple Store", "electronics"),
    (date(2026, 11, 2), "UNITED AIRLINES", 412.30, "Travel", "United Airlines", "transportation"),
    (date(2026, 11, 27), "AMAZON MKTPLACE PMTS", 238.77, "Shopping", "Amazon", "shopping"),
    (date(2026, 11, 27), "TARGET 00012345", 164.20, "Shopping", "Target", "shopping"),
    (date(2026, 11, 28), "OLD NAVY #2231", 142.95, "Shopping", None, "shopping"),
    (date(2026, 12, 9), "ETSY.COM", 84.50, "Shopping", "Etsy", "shopping"),
    (date(2026, 12, 14), "LEGO STORE #0214", 129.99, "Shopping", None, "shopping"),
    (date(2026, 12, 15), "AMAZON MKTPLACE PMTS", 214.58, "Shopping", "Amazon", "shopping"),
    (date(2026, 12, 16), "WILLIAMS SONOMA #112", 96.30, "Shopping", None, "shopping"),
]
TRADER_JOES = "TRADER JOE'S"


def scripted_review(fx: dict) -> dict:
    """Stand-in for the model's review. Every figure is read from the facts, as the real prompt demands."""
    usd = lambda v: f"${v:,.2f}"  # noqa: E731
    cats = {c["category"]: c for c in fx["categories"]}
    mer = {m["merchant"]: m for c in fx["categories"] for m in c.get("top_merchants", [])}
    subs = {s["merchant"]: s for s in fx["subscriptions"]}
    rr = fx["run_rate"]

    def note(cat: str, extra: str) -> dict:
        c = cats[cat]
        return {"category": cat, "note": f"Typical month {usd(c['typical_month'])}, {c['trend']} ({c['trend_pct']:+d}%). {extra}"}

    def cut(name: str, share: float, reason: str) -> dict:
        cost = subs[name]["monthly_cost"] if name in subs else mer[name]["monthly_cost"]
        return {"merchant": name, "est_monthly_savings": round(min(cost * share, cost), 2), "reason": reason}

    eats, luna, deli = mer["UBER EATS"], mer["LUNA TRATTORIA"], mer["CORNER DELI & CAFE"]
    return {
        "generated": DEMO_TODAY.isoformat(),
        "summary": (
            f"A typical month costs {usd(rr['typical_monthly_spend'])}, of which {usd(rr['fixed'])} is fixed (rent, childcare, insurance, "
            f"utilities) and only {rr['discretionary_share_pct']}% is discretionary. Income comfortably covers it. "
            "Dining and streaming are where small habits add up."
        ),
        "unnecessary": [
            cut("UBER EATS", 0.5, f"About {eats['visits_per_month']} orders a month at {usd(eats['avg_ticket'])} each, plus a possible duplicate "
                                  f"{usd(DUPLICATE)} charge on Dec 14-15. Pickup or cooking would roughly halve it."),
            cut("LUNA TRATTORIA", 0.5, f"{luna['visits_per_month']} visits a month at an average ticket of {usd(luna['avg_ticket'])}; "
                                       "one fewer dinner out per month saves about half."),
            cut("NYTIMES DIGITAL", 1.0, f"{usd(subs['NYTIMES DIGITAL']['monthly_cost'])} a month for a news subscription alongside several "
                                        "streaming services; check whether it is still read."),
            cut("MAX", 1.0, "Overlaps Netflix and Disney Plus; rotate one service at a time instead of paying for all three."),
            cut("DISNEY PLUS", 1.0, f"Third video streaming service at {usd(subs['DISNEY PLUS']['monthly_cost'])} a month; pause it between shows."),
        ],
        "category_notes": [
            note("Dining & Coffee", f"The weekday deli lunches ({usd(deli['monthly_cost'])} a month) are deliberate; "
                                    "the real swing is delivery and date-night dinners."),
            note("Groceries", f"Trader Joe's is the anchor at {usd(mer[TRADER_JOES]['monthly_cost'])} a month."),
            note("Subscriptions & Streaming", "Down since Hulu was cancelled; video and news services remain."),
            note("Childcare", "A steady weekly fee, categorized by an override rather than the model."),
        ],
        "tips": [
            f"Order Uber Eats only on days you would not otherwise cook, and check for double charges like the Dec 14-15 pair of {usd(DUPLICATE)}.",
            "Pick one streaming service per month instead of keeping Netflix, Max and Disney Plus running together.",
            f"Treat the {usd(BEST_BUY)} Best Buy purchase as a one-off: it is excluded from the typical-month baseline.",
        ],
    }


def _accounts(today: date) -> list[dict]:
    base = {"institution": BANK, "as_of": today.isoformat()}
    return [
        {**base, "id": "acc_demo_chk", "name": "Everyday Checking", "type": "depository", "subtype": "checking", "last_four": "4821"},
        {**base, "id": "acc_demo_sav", "name": "Rainy Day Savings", "type": "depository", "subtype": "savings", "last_four": "7733"},
        {**base, "id": "acc_demo_cc", "name": "Rewards Visa", "type": "credit", "subtype": "credit_card", "last_four": "9013"},
    ]


def build(today: date) -> tuple[list[dict], list[dict], dict]:
    """Returns (transactions, accounts, merchant->category cache)."""
    rnd = random.Random(2026)
    accts = _accounts(today)
    chk, sav, card = accts
    txns: list[dict] = []
    cache: dict[str, str] = {}
    owed = 0.0  # card balance, paid in full on the 20th

    def add(day: date, desc: str, amount: float, cat: str, typ: str = "card_payment", account=card, cp: str | None = None, hint: str | None = None):
        nonlocal owed
        if day > today:
            return
        amount = round(amount, 2)
        if account is card:
            owed -= amount
        txns.append({
            "id": f"txn_demo_{len(txns) + 1:05d}", "account_id": account["id"],
            "account": f'{account["name"]} ••{account["last_four"]}', "date": day.isoformat(),
            "amount": amount, "description": desc, "counterparty": cp,
            "teller_category": hint or "general", "type": typ, "status": "posted",
        })
        if typ not in {"payment", "transfer", "fee"}:
            cache[categorize.merchant_key(desc, cp)] = cat

    def in_trip(day: date) -> bool:
        return TRIP[0] <= day <= TRIP[1]

    day = START
    while day <= today:
        wd, dom, month = day.weekday(), day.day, day.month
        trend = (month - 1) / 11  # Uber Eats orders creep up through the year
        away = in_trip(day)
        k = LEVEL[month]

        if dom == 1:
            add(day, "ZELLE PAYMENT TO MAPLE PROPERTY MGMT", -1850, "Housing & Rent", "zelle", chk, "Maple Property Mgmt", "loan")
        if dom in (1, 15):
            add(day, "NORTHWIND LABS PAYROLL", 3150, "Income", "ach", chk, "Northwind Labs", "income")
        if (month, dom) == (3, 20):
            add(day, "NORTHWIND LABS BONUS", 2400, "Income", "ach", chk, "Northwind Labs", "income")
        if dom == 2:
            add(day, "TRANSFER TO SAV 7733", -600, "Transfers", "transfer", chk)
            add(day, "TRANSFER FROM CHK 4821", 600, "Transfers", "transfer", sav)
        if dom == 5:
            add(day, "FIDELITY CONTRIBUTION", -800, "Investments", "ach", chk, "Fidelity", "investment")
        if dom == 7:
            add(day, "VERIZON WIRELESS PAYMENT", -85, "Utilities & Phone", "ach", chk, "Verizon", "phone")
            add(day, "CON EDISON BILL", -rnd.uniform(70, 130), "Utilities & Phone", "ach", chk, "Con Edison", "utilities")
        if dom == 10:
            add(day, "GEICO AUTO INSURANCE", -142, "Insurance", "ach", chk, "Geico", "insurance")
        if dom == 12:
            add(day, "COMCAST XFINITY", -79.99, "Utilities & Phone", "ach", chk, "Comcast", "utilities")
        if dom == 28:
            add(day, "INTEREST PAYMENT", round(rnd.uniform(2.4, 3.6), 2), "Income", "interest", sav, None, "income")
        for d0, desc, cp, amt, cat, first, last in SUBS:
            if dom == d0 and (first is None or day >= first) and (last is None or day <= last):
                add(day, desc, -amt(day), cat, "card_payment", card, cp, "entertainment")
        if wd == 0:  # weekly after-school fee keeps the weekly totals even
            add(day, "BRIGHT STEPS ACADEMY", -90, "Education", "card_payment", card, None, "education")
        if dom == 20:
            add(day, "ONLINE PAYMENT TO CRD 9013", -round(owed, 2), "Transfers", "payment", chk)
            add(day, "PAYMENT FROM CHK 4821", round(owed, 2) if owed else 0, "Transfers", "payment", card)

        if not away:
            if wd in (2, 5) and rnd.random() < 0.8:
                add(day, f"TRADER JOES #{rnd.randint(100, 999)}", -rnd.uniform(28, 68), "Groceries", cp="Trader Joe's", hint="groceries")
            if wd == 6 and rnd.random() < 0.6:
                add(day, "WHOLEFDS MKT 10234", -rnd.uniform(45, 110), "Groceries", cp="Whole Foods", hint="groceries")
            if dom == 22:
                add(day, "COSTCO WHSE #0421", -rnd.uniform(150, 230), "Groceries", cp="Costco", hint="groceries")
            if wd < 5 and rnd.random() < 0.55:
                add(day, "CORNER DELI & CAFE", -rnd.uniform(11, 15), "Dining & Coffee", hint="dining")
            if rnd.random() < 0.28 * k:
                add(day, rnd.choice(["STARBUCKS STORE 8821", "BLUE BOTTLE COFFEE"]), -rnd.uniform(5, 9), "Dining & Coffee", hint="dining")
            if rnd.random() < 0.15 * k:
                add(day, rnd.choice(["CHIPOTLE 2231", "SWEETGREEN", "SHAKE SHACK"]), -rnd.uniform(14, 32), "Dining & Coffee", hint="dining")
            if wd in (4, 5) and rnd.random() < 0.3 * k:
                add(day, "LUNA TRATTORIA", -rnd.uniform(62, 110), "Dining & Coffee", hint="dining")
            if rnd.random() < (0.03 + 0.12 * trend) * k:
                add(day, "UBER EATS", -rnd.uniform(22, 41), "Dining & Coffee", cp="Uber Eats", hint="dining")
            if rnd.random() < 0.07:
                add(day, "SHELL OIL 57444", -rnd.uniform(35, 60), "Transportation & Fuel", cp="Shell", hint="fuel")
            if rnd.random() < 0.10 * k:
                add(day, "AMAZON MKTPLACE PMTS", -rnd.uniform(12, 70), "Shopping", cp="Amazon", hint="shopping")
            if rnd.random() < 0.05 * k:
                add(day, "TARGET 00012345", -rnd.uniform(20, 90), "Shopping", cp="Target", hint="shopping")
            if rnd.random() < 0.04:
                add(day, "CVS/PHARMACY #10234", -rnd.uniform(8, 35), "Health & Fitness", cp="CVS", hint="health")
            if rnd.random() < 0.05 * k:
                add(day, "UBER TRIP", -rnd.uniform(12, 30), "Transportation & Fuel", cp="Uber", hint="transport")
            if rnd.random() < 0.03 * k:
                add(day, "AMC THEATRES 0829", -rnd.uniform(18, 40), "Entertainment", cp="AMC Theatres", hint="entertainment")
            if rnd.random() < 0.015:
                add(day, "ATM WITHDRAWAL MAPLE FEDERAL", -60, "Cash & ATM", "atm", chk)
        day += timedelta(days=1)

    for day, desc, amt, cat, cp, hint in ONE_OFFS:
        add(day, desc, -amt, cat, "card_payment", card, cp, hint)

    # Lisbon trip: flights and hotel are booked earlier, local purchases carry a foreign transaction fee.
    add(date(2026, 8, 20), "TAP AIR PORTUGAL", -742.10, "Travel", cp="TAP Air Portugal", hint="transportation")
    add(date(2026, 8, 20), "HOTEL AVENIDA LISBOA", -1180.00, "Travel", cp=None, hint="accommodation")
    local = [("PASTELARIA BELEM LISBOA", "Dining & Coffee", (6, 14)), ("TIME OUT MARKET LISBOA", "Dining & Coffee", (28, 55)),
             ("TASCA DA ESQUINA LISBOA", "Dining & Coffee", (40, 85)), ("MUSEU GULBENKIAN LISBOA", "Entertainment", (10, 25)),
             ("CARRIS TRAM 28 LISBOA", "Transportation & Fuel", (3, 8)), ("FARMACIA CENTRAL LISBOA", "Health & Fitness", (6, 20))]
    d = TRIP[0]
    while d <= TRIP[1]:
        for _ in range(rnd.randint(2, 4)):
            desc, cat, (lo, hi) = rnd.choice(local)
            amt = rnd.uniform(lo, hi)
            add(d, desc, -amt, cat)
            add(d, "FOREIGN TRANSACTION FEE", -amt * 0.03, "Fees & Interest", "fee")
        d += timedelta(days=1)

    # Planted issues in the most recent weeks
    add(date(2026, 12, 13), "BEST BUY 00001234", -BEST_BUY, "Electronics & Software", cp="Best Buy", hint="electronics")
    add(date(2026, 12, 14), "UBER EATS", -DUPLICATE, "Dining & Coffee", cp="Uber Eats", hint="dining")
    add(date(2026, 12, 15), "UBER EATS", -DUPLICATE, "Dining & Coffee", cp="Uber Eats", hint="dining")
    add(date(2026, 11, 30), "OVERDRAFT FEE", -35, "Fees & Interest", "fee", chk)
    for dd, amt in ((date(2026, 12, 4), 98.40), (date(2026, 12, 11), 112.75), (date(2026, 12, 17), 104.20)):
        add(dd, "OSTERIA DEL MARE", -amt, "Dining & Coffee", cp=None, hint="dining")

    start_chk, start_sav = 2400.0, 5200.0
    chk["ledger"] = chk["available"] = round(start_chk + sum(t["amount"] for t in txns if t["account_id"] == chk["id"]), 2)
    sav["ledger"] = sav["available"] = round(start_sav + sum(t["amount"] for t in txns if t["account_id"] == sav["id"]), 2)
    card["ledger"] = round(owed, 2)
    card["available"] = round(8000 - owed, 2)
    return txns, accts, cache


def generate(today: date) -> tuple[list[dict], list[dict]]:
    txns, accts, _ = build(today)
    return txns, accts


def seed(ddir: Path, cache: dict) -> None:
    """Write the scripted stand-ins for what the AI and the user would normally have produced."""
    store.save(ddir / "categories.json", cache)
    store.save(ddir / "overrides.json", FIXTURES["overrides"])
    store.save(ddir / "habits.json", FIXTURES["habits"])
    store.save(ddir / "actions.json", FIXTURES["actions"])
