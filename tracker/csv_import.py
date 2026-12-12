"""Import Bank of America CSV exports (free alternative to a live feed).

Drop files in `imports/`; the file name (without .csv) becomes the account name, e.g.
`imports/BofA Checking 1234.csv`. Re-importing overlapping exports is safe: ids are stable hashes.
Supported layouts: checking/savings ("Date,Description,Amount,Running Bal.") and credit card
("Posted Date,Reference Number,Payee,Address,Amount"). In both, negative = money out, so no sign flip.
"""
from __future__ import annotations

import csv
import hashlib
import re
from collections import Counter
from datetime import datetime
from pathlib import Path

_TRANSFER = re.compile(
    r"online banking transfer|transfer (to|from)|crcardpmt|credit card (bill )?payment|payment[ -]+thank you|"
    r"mobile banking payment|online payment",
    re.I,
)


def _money(s: str) -> float | None:
    s = (s or "").replace(",", "").replace("$", "").strip()
    if not s:
        return None
    neg = s.startswith("(") and s.endswith(")")
    try:
        v = float(s.strip("()"))
    except ValueError:
        return None
    return -v if neg else v


def _date(s: str) -> str | None:
    for fmt in ("%m/%d/%Y", "%m/%d/%y", "%Y-%m-%d"):
        try:
            return datetime.strptime(s.strip(), fmt).date().isoformat()
        except ValueError:
            pass
    return None


def parse_file(path: Path) -> tuple[dict, list[dict]]:
    name = path.stem
    rows = list(csv.reader(path.read_text(encoding="utf-8-sig", errors="replace").splitlines()))
    header_idx = next(
        (i for i, r in enumerate(rows) if r and {"amount"} <= {c.strip().lower() for c in r} and
         (r[0].strip().lower() in ("date", "posted date"))),
        None,
    )
    if header_idx is None:
        raise ValueError(f"{path.name}: no 'Date,...,Amount' header row found")
    header = [c.strip().lower() for c in rows[header_idx]]
    col = {h: i for i, h in enumerate(header)}
    is_card = "payee" in col or "posted date" in col
    desc_col = col.get("payee", col.get("description"))
    if desc_col is None:
        raise ValueError(f"{path.name}: no Description/Payee column")
    bal_col = next((i for h, i in col.items() if h.startswith("running bal")), None)

    acct_id = "csv_" + re.sub(r"[^a-z0-9]+", "_", name.lower()).strip("_")
    last4 = re.findall(r"\d{4}", name)
    account = {
        "id": acct_id,
        "name": name,
        "type": "credit" if is_card else "depository",
        "subtype": "credit_card" if is_card else "checking",
        "last_four": last4[-1] if last4 else "",
        "institution": "Bank of America (CSV)",
        "ledger": None,
        "available": None,
        "as_of": None,
    }

    seen: Counter = Counter()
    txns: list[dict] = []
    balances: list[tuple[str, float]] = []
    for r in rows[header_idx + 1 :]:
        if len(r) <= max(desc_col, col["amount"]):
            continue
        day, amount = _date(r[0]), _money(r[col["amount"]])
        if not day or amount is None:
            continue  # blank lines, "Beginning balance" row, totals
        desc = re.sub(r"\s+", " ", r[desc_col]).strip()
        key = (acct_id, day, round(amount, 2), desc)
        seen[key] += 1
        tid = "csv_" + hashlib.sha1(f"{key}|{seen[key]}".encode()).hexdigest()[:16]
        txns.append(
            {
                "id": tid,
                "account_id": acct_id,
                "account": f"{name}",
                "date": day,
                "amount": amount,
                "description": desc,
                "counterparty": None,
                "teller_category": None,
                "type": "transfer" if _TRANSFER.search(desc) else None,
                "status": "posted",
            }
        )
        if bal_col is not None and len(r) > bal_col and _money(r[bal_col]) is not None:
            balances.append((day, _money(r[bal_col])))
    if txns:
        account["as_of"] = max(t["date"] for t in txns)
    if balances:
        # Exports are usually newest-first; use the balance on the newest row.
        newest_first = balances[0][0] >= balances[-1][0]
        account["ledger"] = (balances[0] if newest_first else balances[-1])[1]
    return account, txns


def merge(folder: Path, txns: list[dict], accounts: list[dict]) -> tuple[list[dict], list[dict], int]:
    files = sorted(folder.glob("*.csv")) if folder.exists() else []
    by_id = {t["id"]: t for t in txns}
    acct_by_id = {a["id"]: a for a in accounts}
    for f in files:
        account, new = parse_file(f)
        for t in new:
            by_id[t["id"]] = t
        acct_by_id[account["id"]] = account
        print(f"[import] {f.name}: {len(new)} transactions")
    return list(by_id.values()), sorted(acct_by_id.values(), key=lambda a: a["name"] or ""), len(files)
