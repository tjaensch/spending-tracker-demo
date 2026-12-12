"""Parse Bank of America credit-card PDF statements into transactions (fills gaps in the bank feed).

Run locally: `python -m tracker.statement_import` reads imports/*.pdf and writes data/statements.json
(only date/description/amount rows; the PDFs, which contain the full card number, are never committed).
The scheduled run merges those rows, skipping any that the live feed already has.
"""
from __future__ import annotations

import hashlib
import re
import sys
from datetime import date, timedelta
from pathlib import Path

from . import store
from .config import ROOT, data_dir

LINE = re.compile(r"^(\d{2}/\d{2})\s+(\d{2}/\d{2})\s+(.+?)\s+(\d{4})\s+(\d{4})\s+(-?[\d,]+\.\d{2})$")
PERIOD = re.compile(r"([A-Z][a-z]+) (\d{1,2}) - ([A-Z][a-z]+) (\d{1,2}), (\d{4})")
MONTHS = {m: i for i, m in enumerate(
    ["January", "February", "March", "April", "May", "June", "July", "August", "September", "October", "November", "December"], 1)}


def _money(s: str) -> float:
    return float(s.replace(",", "").replace("$", ""))


def parse_pdf(path: Path) -> dict:
    import pdfplumber  # local-only dependency (pip install pdfplumber); the cloud run does not need it

    with pdfplumber.open(path) as pdf:
        text = "\n".join((p.extract_text() or "") for p in pdf.pages)
    acct = re.search(r"Account#\s*[\d ]*?(\d{4})\s*\n", text)
    period = PERIOD.search(text)
    if not acct or not period:
        raise ValueError(f"{path.name}: not a recognizable BofA card statement")
    end_year, end_month = int(period.group(5)), MONTHS[period.group(3)]
    rows = []
    for line in text.splitlines():
        m = LINE.match(line.strip())
        if not m or m.group(5) != acct.group(1):
            continue
        mm, dd = map(int, m.group(2).split("/"))
        year = end_year - 1 if mm > end_month else end_year  # a Dec posting on a Jan statement
        rows.append({"date": date(year, mm, dd).isoformat(), "description": re.sub(r"\s+", " ", m.group(3)),
                     "printed_amount": _money(m.group(6))})
    totals = {k: _money(v) for k, v in re.findall(r"(Payments and Other Credits|Purchases and Adjustments|Fees Charged|Interest Charged)\s+(-?\$?[\d,]+\.\d{2})", text)}
    close = re.search(r"Statement Closing Date\s+(\d{2})/(\d{2})/(\d{4})", text)
    bal = re.search(r"New Balance Total\s+\$?([\d,]+\.\d{2})", text)
    closing = date(int(close.group(3)), int(close.group(1)), int(close.group(2))).isoformat() if close else None
    return {"last4": acct.group(1), "rows": rows, "totals": totals, "file": path.name,
            "closing": closing, "balance": _money(bal.group(1)) if bal else None}


def check(parsed: dict) -> list[str]:
    """Compare parsed rows with the statement's own summary totals."""
    pay = round(sum(r["printed_amount"] for r in parsed["rows"] if r["printed_amount"] < 0), 2)
    buy = round(sum(r["printed_amount"] for r in parsed["rows"] if r["printed_amount"] > 0), 2)
    t = parsed["totals"]
    problems = []
    if "Payments and Other Credits" in t and abs(pay - t["Payments and Other Credits"]) > 0.01:
        problems.append(f"credits parsed {pay} vs statement {t['Payments and Other Credits']}")
    expected = t.get("Purchases and Adjustments", 0) + t.get("Fees Charged", 0) + t.get("Interest Charged", 0)
    if abs(buy - expected) > 0.01:
        problems.append(f"purchases parsed {buy} vs statement {round(expected, 2)}")
    return problems


def to_transactions(parsed: dict, account: dict) -> list[dict]:
    seen: dict = {}
    out = []
    for r in parsed["rows"]:
        amount = -r["printed_amount"]  # statement: purchases positive; app: money out negative
        key = (account["id"], r["date"], round(amount, 2), r["description"])
        seen[key] = seen.get(key, 0) + 1
        tid = "stmt_" + hashlib.sha1(f"{key}|{seen[key]}".encode()).hexdigest()[:16]
        is_payment = amount > 0 and r["description"].upper().startswith("PAYMENT")
        out.append({
            "id": tid, "account_id": account["id"],
            "account": f'{account.get("name", "Card")} ••{account.get("last_four", "")}',
            "date": r["date"], "amount": amount, "description": r["description"], "counterparty": None,
            "teller_category": None, "type": "transfer" if is_payment else None, "status": "posted", "source": "statement",
        })
    return out


def merge_with_feed(statement_txns: list[dict], feed_txns: list[dict], window_days: int = 5) -> list[dict]:
    """Add statement rows the live feed lacks. Each feed transaction can account for at most one statement row."""
    pool: dict[tuple, list[date]] = {}
    for t in feed_txns:
        if t.get("source") != "statement":
            pool.setdefault((t["account_id"], round(t["amount"], 2)), []).append(date.fromisoformat(t["date"]))
    out = []
    for s in sorted(statement_txns, key=lambda x: x["date"]):
        d0 = date.fromisoformat(s["date"])
        cands = pool.get((s["account_id"], round(s["amount"], 2)), [])
        hit = next((d for d in cands if abs((d - d0).days) <= window_days), None)
        if hit is not None:
            cands.remove(hit)
        else:
            out.append(s)
    return out


def main() -> int:
    ddir = data_dir()
    accounts = store.load(ddir / "accounts.json", [])
    txns = store.load(ddir / "transactions.json", [])
    feed = [t for t in txns if t.get("source") != "statement"]
    all_rows: list[dict] = []
    balances: list[dict] = []
    for pdf in sorted((ROOT / "imports").glob("*.pdf")):
        parsed = parse_pdf(pdf)
        acct = next((a for a in accounts if str(a.get("last_four")) == parsed["last4"]), None)
        if not acct:
            print(f"[statements] {pdf.name}: no account ending {parsed['last4']}; skipped")
            continue
        problems = check(parsed)
        print(f"[statements] {pdf.name}: {len(parsed['rows'])} rows, card ••{parsed['last4']}" + (f"  CHECK FAILED: {problems}" if problems else "  totals match"))
        all_rows += to_transactions(parsed, acct)
        if parsed["closing"] and parsed["balance"] is not None:
            balances.append({"last4": parsed["last4"], "closing": parsed["closing"], "balance": parsed["balance"]})
    store.save(ddir / "statement_balances.json", sorted(balances, key=lambda b: (b["last4"], b["closing"])))
    store.save(ddir / "statements.json", sorted(all_rows, key=lambda t: (t["date"], t["id"])))
    added = merge_with_feed(all_rows, feed)
    print(f"[statements] {len(all_rows)} parsed rows, {len(added)} not already in the live feed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
