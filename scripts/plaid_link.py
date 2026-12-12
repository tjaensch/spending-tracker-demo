"""One-time local helper: link Bank of America (or any bank) through Plaid Hosted Link.

Usage:
  export PLAID_CLIENT_ID=... PLAID_SECRET=...   # Plaid Dashboard -> Developers -> Keys (Production secret)
  python scripts/plaid_link.py                  # prints a URL; open it, sign in to your bank
Prints the access token to add to the PLAID_ACCESS_TOKENS secret. Hosted Link handles bank OAuth for you,
so no redirect URI or local web server is needed.
"""
import os
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from tracker.plaid import PlaidClient  # noqa: E402


def main() -> int:
    c = PlaidClient()
    created = c.post(
        "/link/token/create",
        {
            "client_name": "Spending Tracker",
            "language": "en",
            "country_codes": ["US"],
            "user": {"client_user_id": "me"},
            "products": ["transactions"],
            "transactions": {"days_requested": 730},
            "hosted_link": {},
        },
    )
    print("\nOpen this URL in your browser and connect your bank:\n\n  " + created["hosted_link_url"] + "\n")
    print("Waiting for you to finish (up to 15 minutes)...")
    deadline = time.time() + 900
    while time.time() < deadline:
        time.sleep(5)
        got = c.post("/link/token/get", {"link_token": created["link_token"]})
        for sess in got.get("link_sessions", []):
            results = (sess.get("results") or {}).get("item_add_results") or []
            if results:
                ex = c.post("/item/public_token/exchange", {"public_token": results[0]["public_token"]})
                print("\nSuccess. Add this to your PLAID_ACCESS_TOKENS secret (comma-separate multiple banks):\n")
                print("  " + ex["access_token"] + "\n")
                print("Keep it private; Trial plans cap you at 10 Items, so don't re-link repeatedly.")
                return 0
    print("Timed out without a completed link.", file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main())
