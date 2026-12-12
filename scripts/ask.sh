#!/usr/bin/env bash
# Ask questions about your spending in plain English (local only). Usage: ./scripts/ask.sh "how much did I spend on dining in November?"
set -euo pipefail
cd "$(dirname "$0")/.."
git pull -q --rebase 2>/dev/null || true   # newest committed data from the scheduled run
[ -d .venv ] || { python3 -m venv .venv && .venv/bin/pip -q install -r requirements.txt; }
exec .venv/bin/python -m tracker.ask "$@"
