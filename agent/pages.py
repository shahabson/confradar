"""Official-page layer: fetch, boilerplate-free text, change detection.

Only pages whose extracted text changed since the last run are handed to the
LLM — that hash cache (data/page_state.json) is the main cost control.
"""
from __future__ import annotations

import hashlib
import json
import re
from datetime import date
from pathlib import Path

from app.config import REPO_ROOT

from agent import http

STATE_PATH = REPO_ROOT / "data" / "page_state.json"
MAX_TEXT_CHARS = 24_000


def html_to_text(html: str) -> str:
    """Boilerplate-free text via trafilatura, with a crude fallback."""
    try:
        import trafilatura

        text = trafilatura.extract(html, include_tables=True, favor_recall=True)
        if text:
            return text[:MAX_TEXT_CHARS]
    except Exception:  # noqa: BLE001 - fall through to the crude path
        pass
    text = re.sub(r"<(script|style)[^>]*>.*?</\1>", " ", html, flags=re.S | re.I)
    text = re.sub(r"<[^>]+>", " ", text)
    text = re.sub(r"\s+", " ", text)
    return text[:MAX_TEXT_CHARS]


def fetch_page(url: str, js: bool = False) -> str:
    """Return extracted text of an official page. `js: true` pages need the
    optional playwright dependency; without it a clear error is raised."""
    if js:
        try:
            from playwright.sync_api import sync_playwright
        except ImportError as exc:
            raise RuntimeError(
                f"{url} needs a headless browser: install the 'js' extra "
                "(uv sync --extra js && uv run playwright install chromium)"
            ) from exc
        with sync_playwright() as p:
            browser = p.chromium.launch()
            page = browser.new_page()
            page.goto(url, wait_until="networkidle", timeout=45_000)
            html = page.content()
            browser.close()
        return html_to_text(html)
    return html_to_text(http.fetch(url, snapshot=True))


class PageState:
    """Persisted per-URL content hashes: has this page changed since last run?"""

    def __init__(self, path: Path = STATE_PATH):
        self.path = path
        try:
            self.state = json.loads(path.read_text())
        except (OSError, json.JSONDecodeError):
            self.state = {}

    @staticmethod
    def _digest(text: str) -> str:
        return hashlib.sha256(text.encode()).hexdigest()

    def changed(self, url: str, text: str) -> bool:
        """Has the page changed since it was last processed successfully?
        Only asks — the new hash is stored by mark(), after extraction worked,
        so a failed extraction (no API credit, timeout) is retried next run."""
        entry = self.state.get(url)
        if entry and entry.get("hash") == self._digest(text):
            entry["last_checked"] = date.today().isoformat()
            return False
        return True

    def mark(self, url: str, text: str) -> None:
        """Record a page as processed: its hash is now the baseline."""
        today = date.today().isoformat()
        self.state[url] = {"hash": self._digest(text),
                           "last_checked": today, "last_changed": today}

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps(self.state, indent=1, sort_keys=True))
