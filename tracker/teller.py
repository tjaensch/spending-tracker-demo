"""Teller.io client (free developer tier, mTLS + per-enrollment access token)."""
from __future__ import annotations

import time
from datetime import date, timedelta
from decimal import Decimal

import requests

BASE = "https://api.teller.io"
PAGE = 500
MAX_PAGES = 60
OVERLAP_DAYS = 10  # pending transactions change id/date when they post


class TellerClient:
    def __init__(self, cert: tuple[str, str] | None = None):
        self.session = requests.Session()
        if cert:
            self.session.cert = cert

    def _get(self, token: str, path: str, params: dict | None = None):
        for attempt in range(4):
            r = self.session.get(BASE + path, auth=(token, ""), params=params, timeout=60)
            if r.status_code in (429, 500, 502, 503, 504) and attempt < 3:
                time.sleep(2 ** attempt * 2)
                continue
            r.raise_for_status()
            return r.json()

    def accounts(self, token: str) -> list[dict]:
        return self._get(token, "/accounts")

    def balances(self, token: str, account_id: str) -> dict | None:
        try:
            return self._get(token, f"/accounts/{account_id}/balances")
        except requests.HTTPError:
            return None

    def transactions(self, token: str, account_id: str, start_date: date | None) -> list[dict]:
        """Full history when start_date is None, otherwise a bounded window."""
        out: list[dict] = []
        if start_date:
            params = {"start_date": start_date.isoformat()}
            return self._get(token, f"/accounts/{account_id}/transactions", params)
        from_id = None
        for _ in range(MAX_PAGES):
            params = {"count": PAGE}
            if from_id:
                params["from_id"] = from_id
            page = self._get(token, f"/accounts/{account_id}/transactions", params)
            if not page:
                break
            out.extend(page)
            if len(page) < PAGE:
                break
            from_id = page[-1]["id"]
        return out


def sync_window(existing: list[dict], account_id: str) -> date | None:
    dates = [t["date"] for t in existing if t["account_id"] == account_id]
    if not dates:
        return None
    return date.fromisoformat(max(dates)) - timedelta(days=OVERLAP_DAYS)


def normalize(raw: dict, account: dict) -> dict:
    """Signed cash flow: negative = money out, positive = money in, for every account type."""
    amount = Decimal(raw["amount"])
    # Teller reports credit-card charges as positive amounts; depository debits are negative.
    flow = -amount if account.get("type") == "credit" else amount
    details = raw.get("details") or {}
    cp = (details.get("counterparty") or {}).get("name")
    return {
        "id": raw["id"],
        "account_id": raw["account_id"],
        "account": f'{account.get("name", "Account")} ••{account.get("last_four", "")}',
        "date": raw["date"],
        "amount": float(flow),
        "description": raw.get("description", ""),
        "counterparty": cp,
        "teller_category": details.get("category"),
        "type": raw.get("type"),
        "status": raw.get("status"),
    }
