"""GitHub Models (free tier) chat client. Auth uses the workflow GITHUB_TOKEN (models: read)."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
import time

import requests

from .config import MODEL

URL = "https://models.github.ai/inference/chat/completions"


class LLMUnavailable(RuntimeError):
    pass


def _use_copilot() -> bool:
    return bool(shutil.which("copilot")) and bool(os.environ.get("COPILOT_GITHUB_TOKEN") or os.environ.get("USE_COPILOT_CLI"))


def available() -> bool:
    return _use_copilot() or bool(os.environ.get("GITHUB_MODELS_TOKEN") or os.environ.get("GITHUB_TOKEN"))


def _extract_json(text: str) -> dict:
    a, b = text.find("{"), text.rfind("}")
    if a < 0 or b < a:
        raise LLMUnavailable(f"no JSON in reply: {text[:200]!r}")
    try:
        return json.loads(text[a : b + 1])
    except json.JSONDecodeError as e:
        raise LLMUnavailable(f"bad JSON: {e}") from e


def _copilot_json(system: str, user: str) -> dict:
    """Uses your Copilot subscription via the Copilot CLI (no tools enabled, empty working dir)."""
    prompt = f"{system}\n\nRespond with a single JSON object only, no commentary.\n\n{user}"
    cmd = ["copilot", "-p", prompt, "-s", "--no-ask-user", "--no-custom-instructions", "--available-tools"]
    if os.environ.get("COPILOT_MODEL"):
        cmd += ["--model", os.environ["COPILOT_MODEL"]]
    last = None
    for attempt in range(3):
        with tempfile.TemporaryDirectory() as cwd:
            try:
                r = subprocess.run(cmd, capture_output=True, text=True, timeout=300, cwd=cwd)
            except subprocess.TimeoutExpired as e:
                last = e
                continue
        if r.returncode == 0:
            try:
                return _extract_json(r.stdout)
            except LLMUnavailable as e:
                last = e
        else:
            last = RuntimeError((r.stderr or r.stdout)[:300])
        time.sleep(3 * (attempt + 1))
    raise LLMUnavailable(f"copilot CLI failed: {last}")


def chat_json(system: str, user: str, max_tokens: int = 3000) -> dict:
    if _use_copilot():
        return _copilot_json(system, user)
    token = os.environ.get("GITHUB_MODELS_TOKEN") or os.environ.get("GITHUB_TOKEN")
    if not token:
        raise LLMUnavailable("no GITHUB_MODELS_TOKEN / GITHUB_TOKEN set")
    body = {
        "model": MODEL,
        "temperature": 0.1,
        "max_tokens": max_tokens,
        "response_format": {"type": "json_object"},
        "messages": [
            {"role": "system", "content": system},
            {"role": "user", "content": user},
        ],
    }
    headers = {
        "Authorization": f"Bearer {token}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
        "Content-Type": "application/json",
    }
    last = None
    for attempt in range(4):
        try:
            r = requests.post(URL, headers=headers, json=body, timeout=120)
        except requests.RequestException as e:
            last = e
            time.sleep(2 ** attempt * 3)
            continue
        if r.status_code in (429, 500, 502, 503, 504):
            last = RuntimeError(f"HTTP {r.status_code}: {r.text[:200]}")
            time.sleep(min(int(r.headers.get("retry-after", 2 ** attempt * 5)), 60))
            continue
        if not r.ok:
            raise LLMUnavailable(f"HTTP {r.status_code}: {r.text[:300]}")
        try:
            return json.loads(r.json()["choices"][0]["message"]["content"])
        except (KeyError, ValueError, json.JSONDecodeError) as e:
            last = RuntimeError(f"unparseable reply ({r.headers.get('content-type')}): {r.text[:200]!r}")
    raise LLMUnavailable(str(last))
