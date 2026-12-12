from datetime import date

from tracker import analysis, categorize, demo, teller


def _tx(i, day, amount, merchant, category="Dining & Coffee"):
    return {"id": f"t{i}", "date": day, "amount": amount, "merchant_key": merchant, "category": category,
            "description": merchant, "status": "posted", "account": "a"}


def test_merchant_key_strips_noise():
    assert categorize.merchant_key("PURCHASE AUTHORIZED ON 12/01 STARBUCKS STORE #8821 NEW YORK NY", None).startswith("STARBUCKS STORE")
    assert categorize.merchant_key("TRADER JOES #12 NY", "Trader Joe's") == "TRADER JOE'S"


def test_credit_card_sign_is_flipped():
    raw = {"id": "t", "account_id": "a", "amount": "42.50", "date": "2026-01-01", "description": "X", "details": {}}
    assert teller.normalize(raw, {"type": "credit"})["amount"] == -42.5
    assert teller.normalize({**raw, "amount": "-42.50"}, {"type": "depository"})["amount"] == -42.5


def test_duplicate_and_spike_detected():
    today = date(2026, 6, 20)
    txns = []
    i = 0
    for m in range(1, 6):  # steady $100/month baseline
        i += 1
        txns.append(_tx(i, f"2026-{m:02d}-10", -100.0, "CAFE"))
    for k, day in enumerate(["2026-06-05", "2026-06-06"]):
        txns.append(_tx(100 + k, day, -48.2, "UBER EATS"))
    txns.append(_tx(200, "2026-06-10", -300.0, "NOBU"))
    kinds = {a["type"] for a in analysis.detect(txns, today, [])}
    assert {"possible_duplicate", "category_spike"} <= kinds


def test_refund_nets_against_category():
    txns = [_tx(1, "2026-06-01", -100.0, "AMAZON", "Shopping"), _tx(2, "2026-06-03", 30.0, "AMAZON", "Shopping")]
    assert analysis.monthly_by_category(txns)["2026-06"]["Shopping"] == 70.0


def test_llm_categories_are_cached_and_validated(monkeypatch):
    monkeypatch.setattr(categorize.llm, "available", lambda: True)
    monkeypatch.setattr(categorize.llm, "chat_json",
                        lambda *a, **k: {"categories": {"CAFE": "Dining & Coffee", "WEIRD": "Not A Category"}})
    txns = [{"id": "1", "account_id": "a", "date": "2026-06-01", "status": "posted", "description": "CAFE", "counterparty": None, "amount": -5, "type": "card_payment", "teller_category": "general"},
            {"id": "2", "account_id": "a", "date": "2026-06-01", "status": "posted", "description": "WEIRD", "counterparty": None, "amount": -5, "type": "card_payment", "teller_category": "dining"}]
    cache: dict = {}
    txns = categorize.apply(txns, cache, {})
    assert cache == {"CAFE": "Dining & Coffee"}
    assert txns[1]["category"] == "Dining & Coffee"  # invalid LLM answer -> bank-category fallback


def test_demo_data_flows_end_to_end():
    txns, _ = demo.generate(date(2026, 6, 20))
    categorize.apply(txns, {}, {})
    assert any(t["category"] == "Transfers" for t in txns)
    assert analysis.detect(txns, date(2026, 6, 20), analysis.subscriptions(txns, date(2026, 6, 20)))


def test_demo_is_consistent_and_its_scripted_review_is_supported_by_the_facts(tmp_path):
    from tracker import facts, insights

    today = demo.DEMO_TODAY
    txns, accts, cache = demo.build(today)
    assert demo.build(today)[0] == txns  # deterministic
    txns = categorize.apply(txns, cache, demo.FIXTURES["overrides"])
    assert not [t for t in txns if t["category"] == "Needs review"]
    assert analysis.integrity(txns, accts, [], today, []) == []  # card payments match on both sides
    subs = analysis.subscriptions(txns, today)
    fx = facts.compute(txns, subs, [], [], today, demo.FIXTURES["habits"])
    scripted = demo.scripted_review(fx)
    review = insights.validate(scripted, fx)
    assert len(review["unnecessary"]) == len(scripted["unnecessary"])  # nothing dropped as unsupported
    assert len(review["category_notes"]) == len(scripted["category_notes"])
    mtd = -sum(t["amount"] for t in analysis.spending(txns) if t["date"][:7] == today.isoformat()[:7])
    income = sum(t["amount"] for t in txns if t["category"] == "Income" and t["date"][:7] == today.isoformat()[:7])
    assert income > mtd  # a friendly demo: the month so far is net positive
    assert any(o["merchant"] == "BEST BUY" for o in fx["one_offs"])  # the scripted tip about it relies on this
    totals = analysis.monthly_by_category(txns)
    months = [sum(v.values()) for m, v in sorted(totals.items())[:-1]]
    assert max(months) / min(months) > 1.3  # months differ visibly, like a real year


def test_bofa_csv_import_is_idempotent_and_handles_layouts(tmp_path):
    from tracker import csv_import

    (tmp_path / "BofA Checking 1234.csv").write_text(
        "Description,,Summary Amt.\nBeginning balance as of 11/01/2026,,\"5,000.00\"\n\n"
        "Date,Description,Amount,Running Bal.\n"
        "11/01/2026,Beginning balance as of 11/01/2026,,\"5,000.00\"\n"
        "11/07/2026,\"CHECKCARD TRADER JOE'S\",\"-45.49\",\"7,104.51\"\n"
        "11/07/2026,\"CHECKCARD TRADER JOE'S\",\"-45.49\",\"7,059.02\"\n"
        "11/05/2026,\"Online Banking transfer to CRD 5678\",\"-1,000.00\",\"7,150.00\"\n"
    )
    (tmp_path / "BofA Visa 5678.csv").write_text(
        "Posted Date,Reference Number,Payee,Address,Amount\n11/06/2026,1,NETFLIX.COM,,-17.99\n"
    )
    txns, accts, n = csv_import.merge(tmp_path, [], [])
    txns2, _, _ = csv_import.merge(tmp_path, txns, accts)
    assert n == 2 and len(txns) == len(txns2) == 4  # same-day identical charges kept, re-import adds nothing
    assert next(a for a in accts if a["last_four"] == "1234")["ledger"] == 7104.51
    assert [t["type"] for t in txns if "transfer" in t["description"]] == ["transfer"]


def test_plaid_sync_flips_sign_and_applies_removals(monkeypatch, tmp_path):
    import os
    from tracker import __main__ as m, plaid

    class C:
        def __init__(self, *a): pass
        def post(self, path, body):
            return {"accounts": [{"account_id": "a1", "name": "Checking", "mask": "1234", "type": "depository", "balances": {"current": 10}}]}
        def sync(self, tok, cur):
            acct = {"account_id": "a1", "name": "Checking", "mask": "1234", "type": "depository", "balances": {"current": 10}}
            return ([{"transaction_id": "p1", "account_id": "a1", "amount": 12.5, "date": "2026-06-01", "name": "Cafe",
                      "merchant_name": "Cafe", "pending": False, "personal_finance_category": {"primary": "FOOD_AND_DRINK"}}],
                    [], ["gone"], "cur2", [acct])
    monkeypatch.setattr(plaid, "PlaidClient", C)
    monkeypatch.setenv("PLAID_ACCESS_TOKENS", "access-production-abcdefghijkl")
    monkeypatch.setenv("PLAID_CLIENT_ID", "x")
    txns, accts, err = m.fetch_plaid([{"id": "gone", "account_id": "a1"}], [], tmp_path)
    assert [t["id"] for t in txns] == ["p1"] and txns[0]["amount"] == -12.5 and err == []
    assert accts[0]["last_four"] == "1234"


def test_plaid_detailed_category_beats_primary():
    from tracker.config import fallback_category

    assert fallback_category("food_and_drink_groceries") == "Groceries"
    assert fallback_category("food_and_drink_restaurant") == "Dining & Coffee"
    assert fallback_category("something_new") == "Other"


def test_copilot_reply_json_extraction():
    from tracker import llm

    assert llm._extract_json('Sure!\n```json\n{"categories": {"A": "Groceries"}}\n```') == {"categories": {"A": "Groceries"}}


def test_untrusted_bank_name_and_pending_dedupe():
    base = {"account_id": "a", "teller_category": "transportation_gas", "type": None}
    txns = [
        {**base, "id": "1", "date": "2026-10-27", "amount": -161.12, "description": "VENUS ON THE HALF SHELL", "counterparty": "Shell", "status": "posted"},
        {**base, "id": "2", "date": "2026-11-27", "amount": -6.46, "description": "JEAN COUTU 0285", "counterparty": "Jean Coutu", "status": "pending"},
        {**base, "id": "3", "date": "2026-11-28", "amount": -6.46, "description": "JEAN COUTU 0285 MONTREAL QC", "counterparty": "Jean Coutu", "status": "posted", "teller_category": "medical_pharmacies_and_supplements"},
        {**base, "id": "4", "date": "2026-11-20", "amount": -580.0, "description": "CS* BRIGHT STEPS COURSEPAY.CME", "counterparty": "Coursera", "status": "posted"},
    ]
    out = categorize.apply(txns, {}, {})
    assert {t["id"] for t in out} == {"1", "3", "4"}  # pending twin dropped
    by = {t["id"]: t for t in out}
    assert by["1"]["category"] == "Needs review" and by["1"]["merchant_key"] == "VENUS ON THE HALF SHELL"
    assert by["4"]["category"] == "Needs review" and "COURSERA" not in by["4"]["merchant_key"]
    assert by["3"]["merchant_key"] == "JEAN COUTU" and by["3"]["category"] == "Health & Fitness"


def test_processor_prefix_is_stripped():
    assert categorize.merchant_key("TST* DOVE DEER", None) == "DOVE DEER"
    assert categorize.merchant_key("CS* BRIGHT STEPS COURSEPAY.CME", None) == "BRIGHT STEPS COURSEPAY.CME"


def test_confident_bank_category_overrides_llm_review():
    t = {"merchant_key": "COSTCO", "name_mismatch": False, "confidence": "VERY_HIGH", "teller_category": "food_and_drink_groceries", "type": None}
    assert categorize.resolve(t, {"COSTCO": "Needs review"}, {}) == "Groceries"
    assert categorize.resolve({**t, "confidence": "LOW"}, {"COSTCO": "Needs review"}, {}) == "Needs review"


def test_data_gap_detected():
    from datetime import date, timedelta
    txns = [{"id": str(i), "account_id": "a", "account": "Card ••1", "date": (date(2026, 1, 1) + timedelta(days=i)).isoformat(), "amount": -5.0}
            for i in list(range(0, 40)) + list(range(80, 120))]
    gaps = analysis.data_gaps(txns)
    assert len(gaps) == 1 and gaps[0]["days"] == 41


def test_known_gap_is_labelled():
    from datetime import date, timedelta
    txns = [{"id": str(i), "account_id": "a", "account": "Card ••6066", "date": (date(2026, 1, 1) + timedelta(days=i)).isoformat(), "amount": -5.0}
            for i in list(range(0, 40)) + list(range(80, 120))]
    g = analysis.data_gaps(txns, [{"account": "6066", "from": "2026-02-01", "to": "2026-03-15", "note": "old card"}])
    assert g[0]["known"] == "old card"


def test_statement_rows_only_fill_what_the_feed_lacks():
    from tracker import statement_import as si

    feed = [{"id": "p1", "account_id": "a", "amount": -10.0, "date": "2026-03-10"}]
    stmt = [{"id": "s1", "account_id": "a", "amount": -10.0, "date": "2026-03-12"},  # same charge, posting date differs
            {"id": "s2", "account_id": "a", "amount": -10.0, "date": "2026-03-13"},  # a second identical charge: kept
            {"id": "s3", "account_id": "a", "amount": -7.5, "date": "2026-03-13"}]
    assert [t["id"] for t in si.merge_with_feed(stmt, feed)] == ["s2", "s3"]
    parsed = {"rows": [{"date": "2026-03-01", "description": "PAYMENT FROM CHK 4329", "printed_amount": -50.0},
                       {"date": "2026-03-02", "description": "GIANT", "printed_amount": 20.0}], "totals": {}}
    out = si.to_transactions(parsed, {"id": "a", "name": "Card", "last_four": "6066"})
    assert [(t["amount"], t["type"]) for t in out] == [(50.0, "transfer"), (-20.0, None)]


def test_integrity_checks_catch_missing_card_data():
    from datetime import date

    accts = [{"id": "chk", "last_four": "4329", "type": "depository", "name": "Chk"},
             {"id": "cc", "last_four": "6066", "type": "credit", "name": "Card", "ledger": 1000.0, "as_of": "2026-06-30"}]
    row = lambda i, a, day, amt, desc, st="posted": {"id": i, "account_id": a, "account": a, "date": day, "amount": amt, "description": desc, "status": st}  # noqa: E731
    txns = [row("c0", "cc", "2026-05-01", -5.0, "SHOP"), row("k0", "chk", "2026-05-01", -5.0, "x"),
            row("o1", "chk", "2026-06-01", -300.0, "Online Banking payment to CRD 6066 Conf"),
            row("i1", "cc", "2026-06-02", 300.0, "PAYMENT FROM CHK 4329 CONF#a"),
            row("o2", "chk", "2026-06-10", -200.0, "Online Banking payment to CRD 6066 Conf"),  # no credit on card
            row("p", "cc", "2026-06-20", -50.0, "PENDING SHOP", "pending")]
    anchors = [{"last4": "6066", "closing": "2026-05-31", "balance": 1100.0}]
    msgs = [f["message"] for f in analysis.integrity(txns, accts, anchors, date(2026, 6, 30))]
    assert len(msgs) == 2 and "200.00" in msgs[0] and "implied" in msgs[1]  # payment gap + balance off by the missing $100 net


def _fx_txns():
    from datetime import date, timedelta

    rows, i = [], 0
    for m in range(1, 11):  # ten months of $100 dining + one $900 one-off; month 5 is flagged unreliable below
        for k in range(4):
            i += 1
            rows.append({"id": f"d{i}", "account_id": "a", "account": "A", "date": f"2026-{m:02d}-{5 + k * 5:02d}", "amount": -25.0,
                         "description": "CAFE", "merchant_key": "CAFE", "category": "Dining & Coffee", "status": "posted"})
        i += 1
        rows.append({"id": f"r{i}", "account_id": "a", "account": "A", "date": f"2026-{m:02d}-01", "amount": -1000.0,
                     "description": "LANDLORD", "merchant_key": "LANDLORD", "category": "Housing & Rent", "status": "posted"})
    rows.append({"id": "big", "account_id": "a", "account": "A", "date": "2026-08-12", "amount": -900.0, "description": "SOFA",
                 "merchant_key": "SOFA", "category": "Home & Garden", "status": "posted"})
    # pad the account so it counts as an established account (>=30 txns) starting in January
    return rows, date(2026, 11, 20)


def test_facts_exclude_unreliable_months_and_one_offs():
    from tracker import facts

    rows, today = _fx_txns()
    fx = facts.compute(rows, [], [{"from": "2026-05-10", "to": "2026-05-20", "days": 10, "known": None}], [], today)
    assert "2026-05" in fx["unreliable_months"] and "2026-05" not in fx["reliable_months_used"]
    dining = next(c for c in fx["categories"] if c["category"] == "Dining & Coffee")
    assert dining["typical_month"] == 100.0 and dining["visits_per_month"] == 4.0
    assert all(c["category"] != "Home & Garden" for c in fx["categories"])  # the $900 sofa is a one-off, not a habit
    assert fx["one_offs"][0]["merchant"] == "SOFA" and fx["run_rate"]["fixed"] == 1000.0


def test_ai_output_is_validated_against_facts():
    from tracker import insights

    facts_ = {"categories": [{"category": "Dining & Coffee", "top_merchants": [{"merchant": "CAFE", "monthly_cost": 100.0}]}],
              "subscriptions": [{"merchant": "NETFLIX", "monthly_cost": 17.99}]}
    out = insights.validate({"summary": "s", "unnecessary": [
        {"merchant": "cafe", "reason": "x", "est_monthly_savings": 500}, {"merchant": "COURSERA", "reason": "made up", "est_monthly_savings": 300}],
        "category_notes": [{"category": "Dining & Coffee", "note": "ok"}, {"category": "Invented", "note": "no"}], "tips": ["t"]}, facts_)
    assert [(u["merchant"], u["est_monthly_savings"]) for u in out["unnecessary"]] == [("CAFE", 100.0)]
    assert [n["category"] for n in out["category_notes"]] == ["Dining & Coffee"]


def test_card_payment_from_savings_matches():
    from datetime import date

    accts = [{"id": "sav", "last_four": "2599", "type": "depository", "name": "Sav"},
             {"id": "cc", "last_four": "6066", "type": "credit", "name": "Card", "ledger": 0.0}]
    row = lambda i, a, day, amt, desc: {"id": i, "account_id": a, "account": a, "date": day, "amount": amt, "description": desc, "status": "posted"}  # noqa: E731
    txns = [row("s0", "sav", "2026-01-01", -1.0, "x"), row("c0", "cc", "2026-01-01", -1.0, "SHOP"),
            row("o", "sav", "2026-02-09", -500.0, "Online Banking payment to CRD 6066 Conf"),
            row("i", "cc", "2026-02-07", 500.0, "PAYMENT FROM SAV 2599 CONF#z")]
    assert analysis.payment_crosscheck(txns, accts, date(2026, 6, 30)) == []


def test_action_list_memory_and_realized_savings():
    from datetime import date

    from tracker import actions

    today = date(2026, 12, 4)
    row = lambda i, day, m, amt: {"id": i, "date": day, "merchant_key": m, "amount": amt, "category": "Dining & Coffee", "status": "posted"}  # noqa: E731
    txns = [row("1", "2026-11-20", "CAFE", -50.0), row("2", "2026-11-10", "GYM", -40.0), row("3", "2026-08-01", "OLD", -20.0)]
    props = [{"merchant": "CAFE", "reason": "r", "est_monthly_savings": 30.0}, {"merchant": "OLD", "reason": "r", "est_monthly_savings": 10.0}]
    acts = actions.update([], props, {"CAFE": 100.0, "OLD": 20.0}, txns, today)
    assert {a["merchant"]: a["status"] for a in acts} == {"CAFE": "open", "OLD": "lapsed"}  # OLD has not charged for 60+ days

    actions.mark(acts, "caf", "cancelled", "", date(2026, 9, 15))
    acts = actions.update(acts, props, {}, txns, today)  # a decided merchant is never re-proposed or reopened
    assert next(a for a in acts if a["merchant"] == "CAFE")["status"] == "cancelled"
    assert [d["merchant"] for d in actions.decided(acts)] == ["CAFE"]

    txns += [row("4", "2026-10-05", "CAFE", -30.0)]  # after cancelling: Oct $30, Nov $50 vs $100 baseline; Sep is the month of the decision
    r = actions.realized(next(a for a in acts if a["merchant"] == "CAFE"), txns, today)
    assert r == {"measured_months": 2, "monthly": 60.0, "total": 120.0}
    assert actions.realized(next(a for a in acts if a["merchant"] == "CAFE"), txns, today, {"2026-11"})["measured_months"] == 1

    import pytest

    with pytest.raises(ValueError):
        actions.mark(acts, "zzz", "kept", "", today)


def test_digest_window_and_week_math():
    from datetime import date, datetime
    from zoneinfo import ZoneInfo

    from tracker import digest

    ny = ZoneInfo("America/New_York")
    assert digest.should_send(datetime(2026, 12, 4, 19, 30, tzinfo=ny), None)
    assert digest.should_send(datetime(2026, 12, 5, 0, 5, tzinfo=ZoneInfo("UTC")), None)  # 7:05pm EST arrives as Saturday UTC
    assert not digest.should_send(datetime(2026, 12, 4, 19, 30, tzinfo=ny), "2026-12-04")  # already sent
    assert not digest.should_send(datetime(2026, 12, 4, 12, 0, tzinfo=ny), None)  # too early
    assert not digest.should_send(datetime(2026, 12, 3, 19, 30, tzinfo=ny), None)  # Thursday
    assert digest.should_send(datetime(2026, 12, 5, 9, 0, tzinfo=ny), None)  # late Saturday-morning attempt still sends
    assert not digest.should_send(datetime(2026, 12, 5, 9, 0, tzinfo=ny), "2026-12-04")  # ...but only once per week
    assert digest.send_day(datetime(2026, 12, 5, 9, 0, tzinfo=ny)).isoformat() == "2026-12-04"
    assert not digest.should_send(datetime(2026, 12, 5, 13, 0, tzinfo=ny), None)  # window closed at noon

    row = lambda i, day, amt, m="CAFE": {"id": i, "account_id": "a", "date": day, "amount": amt, "merchant_key": m, "category": "Dining & Coffee", "status": "posted", "description": m}  # noqa: E731
    txns = [row("1", "2026-12-04", -30.0), row("2", "2026-12-02", -20.0, "NEWPLACE"), row("3", "2026-11-27", -40.0)]
    fx = {"unreliable_months": {}, "run_rate": {"typical_monthly_spend": 1000.0}}
    d = digest.compute(txns, [], [], fx, None, [], date(2026, 12, 4))
    assert d["this_week"] == 50.0 and d["last_week"] == 40.0
    assert [m["merchant"] for m in d["new_merchants"]] == ["NEWPLACE"]


def test_ask_sql_is_read_only_and_exact():
    import pytest

    from tracker import ask

    row = lambda i, day, amt, cat, m="X": {"id": i, "date": day, "amount": amt, "category": cat, "merchant_key": m, "description": m,  # noqa: E731
                                           "account": "a", "account_id": "a", "status": "posted"}
    txns = [row("1", "2026-01-05", -100.0, "Groceries"), row("2", "2026-01-06", 30.0, "Groceries"),  # refund nets against spend
            row("3", "2026-01-07", 3000.0, "Income"), row("4", "2026-02-01", -50.0, "Transfers")]
    db = ask.build_db(txns, {"2026-02"})
    assert ask.run_sql(db, "SELECT SUM(spend) FROM txns WHERE category = 'Groceries'")[1] == [(70.0,)]
    assert ask.run_sql(db, "SELECT SUM(spend) FROM txns WHERE category IN ('Income','Transfers')")[1] == [(0.0,)]
    assert ask.run_sql(db, "SELECT month, spend FROM monthly")[1] == [("2026-01", 70.0)]
    assert ask.run_sql(db, "SELECT reliable FROM txns WHERE id = '4'")[1] == [(0,)]
    for bad in ["DROP TABLE txns", "DELETE FROM txns", "SELECT 1; DELETE FROM txns", "PRAGMA query_only = OFF",
                "ATTACH DATABASE '/tmp/x.db' AS x", "WITH a AS (SELECT 1) DELETE FROM txns", "UPDATE txns SET spend = 0"]:
        with pytest.raises(ValueError):
            ask.run_sql(db, bad)
    assert ask.run_sql(db, "SELECT COUNT(*) FROM txns")[1] == [(4,)]  # nothing was modified


def test_habits_block_suggestions_and_pace_range_is_honest(monkeypatch):
    from datetime import date, timedelta

    from tracker import actions, habits, insights, pace

    hs = [{"merchant": "CORNER DELI", "note": "lunch"}]
    assert habits.match("CORNER DELI AND CAFE", hs) and not habits.match("TASTY WOK", hs)
    acts = [{"merchant": "CORNER DELI AND CAFE", "status": "open", "est_monthly_savings": 20.0, "reason": "r", "since": None, "note": "", "baseline_monthly": 40.0}]
    out = actions.update(acts, [{"merchant": "CORNER DELI AND CAFE", "reason": "r", "est_monthly_savings": 20.0}], {}, [], date(2026, 12, 4), hs)
    assert out[0]["status"] == "kept"  # an open suggestion for a deliberate habit is closed automatically
    facts_ = {"categories": [{"category": "Dining & Coffee", "top_merchants": [{"merchant": "CORNER DELI AND CAFE", "monthly_cost": 40.0},
                                                                              {"merchant": "OTHER CAFE", "monthly_cost": 30.0}]}],
              "subscriptions": [], "unreliable_months": {}, "reliable_months_used": [], "run_rate": {}, "trips": [], "one_offs": []}
    monkeypatch.setattr(insights.llm, "available", lambda: True)
    monkeypatch.setattr(insights.llm, "chat_json", lambda *a, **k: {"summary": "s", "unnecessary": [
        {"merchant": "CORNER DELI AND CAFE", "reason": "x", "est_monthly_savings": 20}, {"merchant": "OTHER CAFE", "reason": "y", "est_monthly_savings": 10}]})
    review = insights.review(facts_, date(2026, 12, 4), [], [], hs)
    assert [u["merchant"] for u in review["unnecessary"]] == ["OTHER CAFE"]  # the deliberate habit is never suggested

    # steady $100/day months: forecast mid-month should be tight, and the range can never start below what is already spent
    rows, months = [], ["2026-0%d" % m for m in range(1, 7)]
    for m in months:
        for day in range(1, 29):
            rows.append({"id": f"{m}{day}", "date": f"{m}-{day:02d}", "amount": -100.0, "category": "Groceries", "merchant_key": "G", "status": "posted", "description": "G"})
    for day in range(1, 11):
        rows.append({"id": f"c{day}", "date": f"2026-07-{day:02d}", "amount": -100.0, "category": "Groceries", "merchant_key": "G", "status": "posted", "description": "G"})
    p = pace.compute(rows, {"reliable_months_used": months}, date(2026, 7, 10))
    assert p["so_far"] == 1000.0 and p["status"] == "in line" and p["range_low"] >= 1000.0
    assert p["range_low"] <= p["expected_finish"] <= p["range_high"] and abs(p["expected_finish"] - 2896.77) < 1


def test_balance_snapshots_catch_missing_transactions_but_not_timing_noise():
    from datetime import date

    from tracker import reconcile

    acct = {"id": "a", "name": "Checking", "last_four": "1", "type": "depository"}
    tx = lambda i, day, amt, st="posted": {"id": i, "account_id": "a", "date": day, "amount": amt, "status": st}  # noqa: E731
    snap = lambda day, bal: {"account_id": "a", "date": day, "ledger": bal}  # noqa: E731
    today = date(2026, 12, 10)

    # consistent history: nothing to report
    txns = [tx("1", "2026-12-02", -10.0), tx("2", "2026-12-04", 100.0)]
    snaps = [snap("2026-12-01", 500.0), snap("2026-12-02", 500.0), snap("2026-12-03", 490.0), snap("2026-12-04", 490.0), snap("2026-12-05", 590.0), snap("2026-12-06", 590.0)]
    assert reconcile.findings(txns, [acct], snaps, today) == []

    # a $40 debit reached the bank balance but never reached our transactions: reported once the next snapshot confirms it
    snaps2 = snaps[:3] + [snap("2026-12-04", 450.0), snap("2026-12-05", 550.0), snap("2026-12-06", 550.0)]
    found = reconcile.findings(txns, [acct], snaps2, today)
    assert len(found) == 1 and "-40.00" in found[0]["message"] and found[0]["date"] == "2026-12-04"
    assert reconcile.findings(txns, [acct], snaps2[:4], today) == []  # newest window is still tentative

    # timing noise: a debit posted on the 3rd shows in the balance a day late, so the offsetting windows cancel out
    txns3 = [tx("1", "2026-12-03", -25.0)]
    snaps3 = [snap("2026-12-02", 500.0), snap("2026-12-03", 500.0), snap("2026-12-04", 475.0), snap("2026-12-05", 475.0)]
    assert reconcile.findings(txns3, [acct], snaps3, today) == []

    # pending rows never explain a balance change, and credit-card balances move the other way
    card = {"id": "a", "name": "Card", "last_four": "2", "type": "credit"}
    txns4 = [tx("1", "2026-12-02", -30.0), tx("2", "2026-12-03", -5.0, "pending")]
    snaps4 = [snap("2026-12-02", 100.0), snap("2026-12-03", 130.0), snap("2026-12-04", 130.0), snap("2026-12-05", 130.0)]
    assert reconcile.findings(txns4, [card], snaps4, today) == []
    assert [s["ledger"] for s in reconcile.record([], [{"id": "a", "ledger": 1.234, "as_of": "2026-12-04"}, {"id": "csv_x", "ledger": 5, "as_of": "2026-12-04"}])] == [1.23]
