"""Regenerate the README/blog screenshots from the synthetic demo data.

    pip install playwright            # uses your installed Google Chrome, no browser download
    python scripts/screenshots.py
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "docs" / "images"
DIGEST_DAY = "2026-12-11"  # the Friday before the demo "today"

# (file name, CSS selector or None for the first screen)
SHOTS = [
    ("dashboard-overview.png", None),
    ("spending-profile.png", "#profile"),
    ("action-list.png", "#actions"),
    ("ai-review.png", "#ai"),
    ("charts-monthly.png", ".grid.two >> nth=0"),
    ("charts-cumulative.png", ".grid.two >> nth=1"),
    ("anomalies.png", "#anomalies"),
    ("subscriptions.png", "#subs"),
]


def run(*args: str, env: dict[str, str]) -> None:
    subprocess.run([sys.executable, "-W", "ignore", *args], cwd=ROOT, env={**os.environ, **env}, check=True, stdout=subprocess.DEVNULL)


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as tmp:
        env = {"TRACKER_DATA_DIR": f"{tmp}/data", "TRACKER_OUT_DIR": f"{tmp}/out"}
        run("-m", "tracker", "demo", "--dir", tmp, env=env)
        run("-m", "tracker.digest", "--dry-run", "--today", DIGEST_DAY, env=env)
        with sync_playwright() as p:
            browser = p.chromium.launch(channel="chrome")
            page = browser.new_page(viewport={"width": 1240, "height": 820}, device_scale_factor=2)
            page.goto(f"file://{tmp}/out/dashboard.html")
            page.wait_for_timeout(1200)  # let Chart.js finish animating
            shutil.copy(f"{tmp}/out/dashboard.html", ROOT / "docs" / "dashboard.html")  # live demo via GitHub Pages
            for name, selector in SHOTS:
                if selector is None:
                    page.screenshot(path=str(OUT / name))
                else:
                    page.locator(selector).first.screenshot(path=str(OUT / name))
            page.screenshot(path=str(OUT / "dashboard-full.png"), full_page=True)
            page.set_viewport_size({"width": 720, "height": 900})
            page.goto(f"file://{tmp}/out/digest.html")
            page.screenshot(path=str(OUT / "weekly-digest.png"), full_page=True)
            browser.close()
    print(f"wrote screenshots to {OUT}")


if __name__ == "__main__":
    main()
