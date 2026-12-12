"""CLI: `python -m tracker run` (scheduled job) and `python -m tracker demo` (synthetic data)."""
from __future__ import annotations

import argparse
import os
import sys
import tempfile
from datetime import date
from pathlib import Path

from . import actions as actions_mod, analysis, categorize, pace as pace_mod, reconcile, csv_import, facts, insights, plaid, report, statement_import, store, teller
from .config import ROOT, data_dir, out_dir, reports_dir


def _cert_paths(tmp: Path) -> tuple[str, str] | None:
    cert, key = os.environ.get("TELLER_CERT"), os.environ.get("TELLER_KEY")
    if cert and key:
        c, k = tmp / "cert.pem", tmp / "key.pem"
        c.write_text(cert)
        k.write_text(key)
        k.chmod(0o600)
        return str(c), str(k)
    if os.environ.get("TELLER_CERT_FILE") and os.environ.get("TELLER_KEY_FILE"):
        return os.environ["TELLER_CERT_FILE"], os.environ["TELLER_KEY_FILE"]
    return None


def fetch(txns: list[dict], accounts: list[dict]) -> tuple[list[dict], list[dict], list[str]]:
    tokens = [t.strip() for t in os.environ.get("TELLER_ACCESS_TOKENS", "").split(",") if t.strip()]
    errors: list[str] = []
    if not tokens:
        print("[fetch] TELLER_ACCESS_TOKENS not set; skipping fetch")
        return txns, accounts, errors
    with tempfile.TemporaryDirectory() as tmp:
        client = teller.TellerClient(_cert_paths(Path(tmp)))
        acct_by_id = {a["id"]: a for a in accounts}
        for token in tokens:
            try:
                remote_accounts = client.accounts(token)
            except Exception as e:  # noqa: BLE001 - report and keep going with other enrollments
                errors.append(f"accounts: {e}")
                continue
            for acct in remote_accounts:
                if acct.get("status") == "closed":
                    continue
                try:
                    start = teller.sync_window(txns, acct["id"])
                    raw = client.transactions(token, acct["id"], start)
                except Exception as e:  # noqa: BLE001
                    errors.append(f"transactions {acct.get('name')}: {e}")
                    continue
                bal = client.balances(token, acct["id"]) or {}
                acct_by_id[acct["id"]] = {
                    "id": acct["id"],
                    "name": acct.get("name"),
                    "type": acct.get("type"),
                    "subtype": acct.get("subtype"),
                    "last_four": acct.get("last_four"),
                    "institution": (acct.get("institution") or {}).get("name"),
                    "ledger": bal.get("ledger"),
                    "available": bal.get("available"),
                    "as_of": date.today().isoformat(),
                }
                # Replace the whole sync window so pending->posted changes don't leave duplicates.
                txns = [t for t in txns if t["account_id"] != acct["id"] or (start and t["date"] < start.isoformat())]
                txns += [teller.normalize(r, acct) for r in raw]
                print(f"[fetch] {acct.get('name')} ••{acct.get('last_four')}: {len(raw)} transactions")
    return txns, sorted(acct_by_id.values(), key=lambda a: a["name"] or ""), errors


def fetch_plaid(txns: list[dict], accounts: list[dict], ddir: Path) -> tuple[list[dict], list[dict], list[str]]:
    tokens = [t.strip() for t in os.environ.get("PLAID_ACCESS_TOKENS", "").split(",") if t.strip()]
    errors: list[str] = []
    if not tokens or not os.environ.get("PLAID_CLIENT_ID"):
        return txns, accounts, errors
    client = plaid.PlaidClient()
    cursors = store.load(ddir / "plaid_cursors.json", {})
    by_id = {t["id"]: t for t in txns}
    acct_by_id = {a["id"]: a for a in accounts}
    for token in tokens:
        key = token[-12:]  # cursor key that doesn't expose the full token
        try:
            added, modified, removed, cursor, remote = client.sync(token, cursors.get(key))
        except Exception as e:  # noqa: BLE001
            errors.append(f"plaid sync: {e}")
            continue
        try:  # /transactions/sync does not reliably return every account, so ask for them explicitly
            remote = client.post("/accounts/get", {"access_token": token})["accounts"] or remote
        except Exception as e:  # noqa: BLE001
            errors.append(f"plaid accounts: {e}")
        remote_by_id = {a["account_id"]: a for a in remote}
        for a in remote:
            acct_by_id[a["account_id"]] = plaid.normalize_account(a) | {"as_of": date.today().isoformat()}
        for raw in added + modified:
            acct = remote_by_id.get(raw["account_id"], {})
            by_id[raw["transaction_id"]] = plaid.normalize(raw, acct)
        for tid in removed:
            by_id.pop(tid, None)
        cursors[key] = cursor
        print(f"[plaid] +{len(added)} ~{len(modified)} -{len(removed)}")
    store.save(ddir / "plaid_cursors.json", cursors)
    return list(by_id.values()), sorted(acct_by_id.values(), key=lambda a: a["name"] or ""), errors


def process(txns: list[dict], accounts: list[dict], today: date, ddir: Path, rdir: Path, odir: Path, scripted_review=None) -> None:
    cache = store.load(ddir / "categories.json", {})
    overrides = store.load(ddir / "overrides.json", {})
    txns = categorize.apply(txns, cache, overrides)
    subs = analysis.subscriptions(txns, today)
    known = store.load(ddir / "known_gaps.json", [])
    gaps = analysis.data_gaps(txns, known)
    snapshots = reconcile.record(store.load(ddir / "balances.json", []), accounts)
    store.save(ddir / "balances.json", snapshots)
    integrity = analysis.integrity(txns, accounts, store.load(ddir / "statement_balances.json", []), today, snapshots)
    habits = store.load(ddir / "habits.json", [])
    fx = facts.compute(txns, subs, gaps, integrity, today, habits)
    anomalies = analysis.detect(txns, today, subs, set(fx["unreliable_months"]))
    saved_actions = store.load(ddir / "actions.json", [])
    review = insights.review(fx, today, anomalies, actions_mod.decided(saved_actions), habits)
    if not review and scripted_review:  # offline demo: scripted stand-in for the model
        review = insights.validate(scripted_review(fx), fx) | {"generated": today.isoformat()}
    review = review or store.load(ddir / "insights.json", {})
    new_actions = actions_mod.update(saved_actions, review.get("unnecessary", []), insights.monthly_costs(fx), txns, today, habits)
    store.save(ddir / "actions.json", new_actions)
    action_view = actions_mod.summarize(new_actions, txns, today, set(fx["unreliable_months"]))

    store.save_transactions(ddir / "transactions.json", txns)
    store.save(ddir / "accounts.json", accounts)
    store.save(ddir / "categories.json", cache)
    store.save(ddir / "insights.json", review)
    if not (ddir / "overrides.json").exists():
        store.save(ddir / "overrides.json", {})

    view = report.build_view(txns, accounts, anomalies, subs, review, today, known, integrity, fx, action_view, pace_mod.compute(txns, fx, today))
    rdir.mkdir(parents=True, exist_ok=True)
    (rdir / "latest.md").write_text(report.render_markdown(view))
    report.render_html(view, odir / "dashboard.html")
    print(f"[report] {len(txns)} transactions, {len(anomalies)} flags, {len(subs)} subscriptions")


def cmd_run(args) -> int:
    ddir = data_dir()
    txns = store.load(ddir / "transactions.json", [])
    accounts = store.load(ddir / "accounts.json", [])
    errors: list[str] = []
    if not args.no_fetch:
        txns, accounts, errors = fetch(txns, accounts)
    if not args.no_fetch:
        txns, accounts, perr = fetch_plaid(txns, accounts, ddir)
        errors += perr
    txns, accounts, _ = csv_import.merge(Path(os.environ.get("TRACKER_IMPORTS_DIR", ROOT / "imports")), txns, accounts)
    # Statement rows fill gaps in the live feed; recomputed each run so a later Plaid backfill replaces them.
    txns = [t for t in txns if t.get("source") != "statement"]
    txns += statement_import.merge_with_feed(store.load(ddir / "statements.json", []), txns)
    process(txns, accounts, date.today(), ddir, reports_dir(), out_dir())
    for e in errors:
        print(f"[error] {e}", file=sys.stderr)
    return 1 if errors else 0


def cmd_demo(args) -> int:
    from . import demo

    base = Path(args.dir)
    today = date.fromisoformat(args.today) if args.today else demo.DEMO_TODAY
    txns, accounts, cache = demo.build(today)
    os.environ.pop("GITHUB_TOKEN", None)
    os.environ.pop("GITHUB_MODELS_TOKEN", None)
    demo.seed(base / "data", cache)
    process(txns, accounts, today, base / "data", base / "reports", base / "out", scripted_review=demo.scripted_review)
    print(f"[demo] open {base / 'out' / 'dashboard.html'}")
    return 0


def main() -> int:
    p = argparse.ArgumentParser(prog="tracker")
    sub = p.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run", help="fetch, categorize, analyze, render")
    r.add_argument("--no-fetch", action="store_true", help="reuse stored data only")
    r.set_defaults(fn=cmd_run)
    d = sub.add_parser("demo", help="render a dashboard from synthetic data")
    d.add_argument("--dir", default=".demo")
    d.add_argument("--today", help="anchor date YYYY-MM-DD (default: the fixed demo date, so output is reproducible)")
    d.set_defaults(fn=cmd_demo)
    args = p.parse_args()
    return args.fn(args)


if __name__ == "__main__":
    sys.exit(main())
