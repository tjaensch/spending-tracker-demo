"""Plaid client (free Trial plan: real data, 10 production Items). Uses /transactions/sync."""
from __future__ import annotations

import os
import time

import requests

HOSTS = {"production": "https://production.plaid.com", "sandbox": "https://sandbox.plaid.com"}


class PlaidClient:
    def __init__(self, client_id: str | None = None, secret: str | None = None, env: str | None = None):
        self.client_id = client_id or os.environ["PLAID_CLIENT_ID"]
        self.secret = secret or os.environ["PLAID_SECRET"]
        self.base = HOSTS[env or os.environ.get("PLAID_ENV", "production")]
        self.session = requests.Session()

    def post(self, path: str, body: dict) -> dict:
        payload = {"client_id": self.client_id, "secret": self.secret, **body}
        for attempt in range(4):
            r = self.session.post(self.base + path, json=payload, timeout=60)
            if r.status_code in (429, 500, 502, 503, 504) and attempt < 3:
                time.sleep(2 ** attempt * 2)
                continue
            if not r.ok:
                try:
                    err = r.json()
                    raise RuntimeError(f"Plaid {path}: {err.get('error_code')} {err.get('error_message')}")
                except ValueError:
                    r.raise_for_status()
            return r.json()

    def sync(self, access_token: str, cursor: str | None) -> tuple[list, list, list, str, list]:
        """Returns (added, modified, removed_ids, next_cursor, accounts)."""
        for attempt in range(4):
            start, added, modified, removed, accounts = cursor, [], [], [], []
            cur = start
            try:
                while True:
                    body = {"access_token": access_token, "count": 500}
                    if cur:
                        body["cursor"] = cur
                    d = self.post("/transactions/sync", body)
                    added += d["added"]
                    modified += d["modified"]
                    removed += [x["transaction_id"] for x in d["removed"]]
                    accounts = d.get("accounts", accounts)
                    cur = d["next_cursor"]
                    if not d["has_more"]:
                        return added, modified, removed, cur, accounts
            except RuntimeError as e:
                # Data changed mid-pagination (common while history is still loading): restart from the saved cursor.
                if "MUTATION_DURING_PAGINATION" not in str(e) or attempt == 3:
                    raise
                time.sleep(3)


def normalize(raw: dict, account: dict) -> dict:
    """Plaid: positive amount = money out. Flip so negative = money out everywhere."""
    pfc = raw.get("personal_finance_category") or {}
    desc = raw.get("original_description") or raw.get("name") or ""
    return {
        "id": raw["transaction_id"],
        "account_id": raw["account_id"],
        "account": f'{account.get("name", "Account")} ••{account.get("mask") or ""}',
        "date": raw.get("date") or raw.get("authorized_date"),
        "amount": -float(raw["amount"]),
        "description": desc,
        "counterparty": raw.get("merchant_name"),
        "teller_category": (pfc.get("detailed") or pfc.get("primary") or "").lower() or None,
        "type": "transfer" if (pfc.get("primary") or "") in ("TRANSFER_IN", "TRANSFER_OUT", "LOAN_PAYMENTS") else None,
        "status": "pending" if raw.get("pending") else "posted",
        "confidence": pfc.get("confidence_level"),
        "pending_id": raw.get("pending_transaction_id"),
    }


def normalize_account(a: dict, institution: str | None = None) -> dict:
    bal = a.get("balances") or {}
    return {
        "id": a["account_id"],
        "name": a.get("name"),
        "type": "credit" if a.get("type") == "credit" else "depository",
        "subtype": a.get("subtype"),
        "last_four": a.get("mask"),
        "institution": institution or "Plaid",
        "ledger": bal.get("current"),
        "available": bal.get("available"),
    }
