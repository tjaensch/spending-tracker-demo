"""Tiny JSON persistence helpers (git-friendly: one transaction per line)."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any


def load(path: Path, default: Any) -> Any:
    if not path.exists():
        return default
    return json.loads(path.read_text())


def save(path: Path, obj: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(obj, indent=1, sort_keys=True, ensure_ascii=False) + "\n")


def save_transactions(path: Path, txns: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    rows = sorted(txns, key=lambda t: (t["date"], t["id"]))
    body = ",\n".join(json.dumps(t, sort_keys=True, ensure_ascii=False) for t in rows)
    path.write_text("[\n" + body + "\n]\n" if rows else "[]\n")
