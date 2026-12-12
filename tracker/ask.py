"""Ask your own data in plain English. The AI writes one read-only SQL query, code runs it, the numbers are exact.

Local only:  ./scripts/ask.sh "how much did I spend on groceries in 2026?"   (or no argument for an interactive prompt)
Your Copilot subscription (via the Copilot CLI) writes the SQL and phrases the answer; SQLite computes every figure.
"""
from __future__ import annotations

import json
import os
import re
import sqlite3
import sys
from datetime import date

from . import facts, habits as habits_mod, llm, store
from .config import data_dir, tier
from .digest import load_context

ROW_CAP = 200
SCHEMA = """\
Table txns (one row per bank/card transaction, USD):
  id TEXT, date TEXT 'YYYY-MM-DD', month TEXT 'YYYY-MM', year INTEGER, weekday INTEGER (0=Mon..6=Sun),
  account TEXT, description TEXT (raw bank text), merchant TEXT (cleaned, UPPERCASE), category TEXT, tier TEXT
  ('fixed'|'essential'|'discretionary'|'unclassified'|'non-spending'), amount REAL (signed cash flow: negative = money out),
  spend REAL (dollars spent, positive; refunds negative; 0 for income, transfers and investments), status TEXT
  ('posted'|'pending'), trip INTEGER (1 = during a trip), one_off INTEGER (1 = single large non-recurring purchase),
  reliable INTEGER (0 = the month has incomplete bank data, totals for it are understated),
  deliberate INTEGER (1 = merchant is on the user's deliberate-habits list, e.g. weekday lunches)
Categories: Groceries, Dining & Coffee, Bars & Alcohol, Transportation & Fuel, Travel, Housing & Rent, Utilities & Phone,
  Insurance, Health & Fitness, Personal Care, Shopping, Home & Garden, Electronics & Software, Subscriptions & Streaming,
  Entertainment, Education, Childcare, Gifts & Charity, Pets, Cash & ATM, Fees & Interest, Taxes, Other, Needs review, Income,
  Transfers, Investments.
View monthly(month, category, spend): total spend per month and category.
"""
SQL_SYSTEM = (
    "You translate a question about personal spending into ONE read-only SQLite SELECT (CTEs allowed). "
    "Use `spend` for questions about spending; use `amount` for cash flow and income (category = 'Income'). "
    "Merchants are uppercase: match with LIKE '%NAME%'. Today is {today}. Interpret 'last month', 'this year' etc. from today. "
    "Order results sensibly and add LIMIT for lists. Never modify data. "
    'Return JSON {{"sql": "<query>"}}, or {{"sql": null, "reason": "<why it cannot be answered>"}}.\n\n' + SCHEMA
)
ANSWER_SYSTEM = (
    "Answer the user's question in 1-3 plain sentences using ONLY the result rows provided. Copy numbers exactly "
    "(round dollars to whole dollars unless under $100). If the rows are empty, say nothing matched. "
    'Return JSON {"answer": "<text>"}.'
)


def build_db(txns: list[dict], unreliable: set[str], habits: list[dict] | None = None) -> sqlite3.Connection:
    trips = facts.trip_windows(txns)
    oneoffs = facts.one_off_ids(txns)
    db = sqlite3.connect(":memory:")
    db.execute(
        "CREATE TABLE txns (id TEXT, date TEXT, month TEXT, year INTEGER, weekday INTEGER, account TEXT, description TEXT, merchant TEXT, "
        "category TEXT, tier TEXT, amount REAL, spend REAL, status TEXT, trip INTEGER, one_off INTEGER, reliable INTEGER, deliberate INTEGER)"
    )
    rows = []
    for t in txns:
        d = date.fromisoformat(t["date"])
        non_spend = t["category"] in {"Income", "Transfers", "Investments"}
        rows.append((
            t["id"], t["date"], t["date"][:7], d.year, d.weekday(), t["account"], t["description"], t["merchant_key"], t["category"],
            "non-spending" if non_spend else tier(t["category"]), t["amount"], 0.0 if non_spend else -t["amount"], t.get("status"),
            int(any(a <= d <= b for a, b in trips)), int(t["id"] in oneoffs), int(t["date"][:7] not in unreliable), int(habits_mod.match(t["merchant_key"], habits or [])),
        ))
    db.executemany("INSERT INTO txns VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", rows)
    db.execute("CREATE VIEW monthly AS SELECT month, category, ROUND(SUM(spend), 2) AS spend FROM txns WHERE spend <> 0 GROUP BY month, category")
    db.commit()
    return db


_ALLOWED = {sqlite3.SQLITE_SELECT, sqlite3.SQLITE_READ, sqlite3.SQLITE_FUNCTION, sqlite3.SQLITE_RECURSIVE}


def run_sql(db: sqlite3.Connection, sql: str) -> tuple[list[str], list[tuple]]:
    """Execute untrusted SQL read-only: one statement, SELECT/READ/FUNCTION only, bounded work."""
    sql = sql.strip().rstrip(";")
    if not re.match(r"(?is)^\s*(select|with)\b", sql):
        raise ValueError("only SELECT queries are allowed")
    db.execute("PRAGMA query_only = ON")
    db.set_authorizer(lambda action, *_: sqlite3.SQLITE_OK if action in _ALLOWED else sqlite3.SQLITE_DENY)
    steps = [0]

    def guard() -> int:
        steps[0] += 1
        return 1 if steps[0] > 2000 else 0  # about 2 billion VM instructions

    db.set_progress_handler(guard, 1_000_000)
    try:
        cur = db.execute(sql)
        rows = cur.fetchmany(ROW_CAP + 1)
        return [c[0] for c in cur.description], rows
    except (sqlite3.DatabaseError, sqlite3.Warning) as e:  # multi-statement SQL raises Warning before Python 3.12
        raise ValueError(str(e)) from e
    finally:
        db.set_progress_handler(None, 0)
        db.set_authorizer(lambda *_: sqlite3.SQLITE_OK)  # set_authorizer(None) only clears it on Python 3.11+


def _fmt(v) -> str:
    if isinstance(v, float):
        return f"{v:,.2f}"
    return "" if v is None else str(v)


def table(cols: list[str], rows: list[tuple], limit: int = 30) -> str:
    body = [[_fmt(v) for v in r] for r in rows[:limit]]
    widths = [max(len(c), *(len(r[i]) for r in body)) if body else len(c) for i, c in enumerate(cols)]
    line = lambda cells: "  ".join(c.rjust(w) if re.fullmatch(r"-?[\d,]+(\.\d+)?", c) else c.ljust(w) for c, w in zip(cells, widths))  # noqa: E731
    out = [line(cols), line(["-" * w for w in widths])] + [line(r) for r in body]
    if len(rows) > limit:
        out.append(f"... {len(rows) - limit}+ more rows")
    return "\n".join(out)


def ask(db: sqlite3.Connection, question: str, today: date) -> dict:
    system = SQL_SYSTEM.format(today=today.isoformat())
    prompt, last_err = f"Question: {question}", None
    for _ in range(2):  # one retry with the database error fed back
        out = llm.chat_json(system, prompt if last_err is None else f"{prompt}\n\nYour previous SQL failed: {last_err}. Fix it.")
        sql = out.get("sql")
        if not sql:
            return {"sql": None, "reason": out.get("reason", "The question could not be answered from this data.")}
        try:
            cols, rows = run_sql(db, sql)
            break
        except ValueError as e:
            last_err = str(e)
    else:
        return {"sql": sql, "reason": f"The query failed twice: {last_err}"}
    answer = ""
    try:
        res = [dict(zip(cols, r)) for r in rows[:50]]
        answer = str(llm.chat_json(ANSWER_SYSTEM, json.dumps({"question": question, "columns": cols, "rows": res}, default=str)).get("answer", ""))
    except llm.LLMUnavailable:
        pass
    return {"sql": sql, "cols": cols, "rows": rows, "answer": answer}


def render(res: dict, unreliable: set[str]) -> str:
    if not res.get("sql") or "rows" not in res:
        return res.get("reason", "No answer.") + (f"\n\nSQL tried:\n{res['sql']}" if res.get("sql") else "")
    parts = [res["answer"], "", table(res["cols"], res["rows"]), "", "SQL used:", res["sql"]]
    if len(res["rows"]) > ROW_CAP:
        parts.append(f"(result truncated at {ROW_CAP} rows)")
    recent_bad = sorted(m for m in unreliable if m >= "2026-01")
    if recent_bad:
        parts += ["", "Note: months with incomplete bank data (totals understated): " + ", ".join(recent_bad)]
    return "\n".join(p for p in parts if p is not None)


def main() -> int:
    os.environ.setdefault("USE_COPILOT_CLI", "1")  # local runs use your Copilot subscription
    today = date.today()
    txns, _accounts, _anomalies, fx, _av, _integrity = load_context(data_dir(), today)
    unreliable = set(fx["unreliable_months"])
    db = build_db(txns, unreliable, store.load(data_dir() / "habits.json", []))
    questions = [" ".join(sys.argv[1:])] if len(sys.argv) > 1 else None
    while True:
        q = questions[0] if questions else input("ask> ").strip()
        if not q or q.lower() in {"exit", "quit"}:
            return 0
        try:
            print("\n" + render(ask(db, q, today), unreliable) + "\n")
        except llm.LLMUnavailable as e:
            print(f"AI unavailable: {e}", file=sys.stderr)
            return 1
        if questions:
            return 0


if __name__ == "__main__":
    sys.exit(main())
