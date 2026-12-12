#!/usr/bin/env bash
# Download the newest dashboard from the latest successful "Weekly refresh" run and open it.
set -euo pipefail
cd "$(dirname "$0")/.."
REPO=${REPO:-$(gh repo view --json nameWithOwner --jq .nameWithOwner)}  # run from your private clone, or set REPO=owner/name
ID=$(gh run list --repo "$REPO" --workflow weekly-refresh.yml --status success --limit 1 --json databaseId --jq '.[0].databaseId')
rm -rf out && gh run download "$ID" --repo "$REPO" -n dashboard -D out
F="$PWD/out/dashboard.html"
echo "Downloaded run $ID -> $F"
if command -v explorer.exe >/dev/null; then explorer.exe "$(wslpath -w "$F")" || true   # WSL: default Windows browser
elif command -v xdg-open >/dev/null; then xdg-open "$F" || true
fi
