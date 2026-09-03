"""Feed fetching: honest User-Agent, retries, snapshot archive, offline mode."""
from __future__ import annotations

import hashlib
import time
from datetime import date
from pathlib import Path

import httpx

from app.config import REPO_ROOT, settings

SNAPSHOT_DIR = REPO_ROOT / "data" / "snapshots"

# offline mode: maps a URL to a file under the given directory (for tests /
# air-gapped runs). Set by the CLI via set_offline().
_offline_dir: Path | None = None

OFFLINE_MAP = {
    "raw.githubusercontent.com/huggingface/ai-deadlines/main/src/data/conferences/":
        "ai-deadlines/src/data/conferences/",
    "raw.githubusercontent.com/ccfddl/ccf-deadlines/main/conference/":
        "ccf-deadlines/conference/",
    "raw.githubusercontent.com/sec-deadlines/sec-deadlines.github.io/master/_data/conferences.yml":
        "sec-deadlines.github.io/_data/conferences.yml",
    "raw.githubusercontent.com/acl-org/aclrollingreview/main/dates.md":
        "aclrollingreview/dates.md",
    "raw.githubusercontent.com/acl-org/acl-anthology/master/data/xml/":
        "acl-anthology/data/xml/",
}


def set_offline(directory: str | Path | None) -> None:
    global _offline_dir
    _offline_dir = Path(directory) if directory else None


def _offline_path(url: str) -> Path | None:
    if _offline_dir is None:
        return None
    for prefix, local in OFFLINE_MAP.items():
        idx = url.find(prefix)
        if idx != -1:
            suffix = url[idx + len(prefix):]
            return _offline_dir / (local + suffix)
    return None


def _user_agent() -> str:
    contact = settings.contact_email or "confradar (local dev)"
    return f"ConfRadar-agent/0.1 (+{contact})"


def fetch(url: str, *, snapshot: bool = True, retries: int = 3, pause: float = 2.0) -> str:
    """GET a feed URL (or its offline copy). Raises on final failure."""
    local = _offline_path(url)
    if local is not None:
        return local.read_text()

    last_err: Exception | None = None
    for attempt in range(retries):
        try:
            resp = httpx.get(
                url,
                headers={"User-Agent": _user_agent()},
                timeout=30,
                follow_redirects=True,
            )
            resp.raise_for_status()
            text = resp.text
            if snapshot:
                day_dir = SNAPSHOT_DIR / date.today().isoformat()
                day_dir.mkdir(parents=True, exist_ok=True)
                name = hashlib.sha256(url.encode()).hexdigest()[:16] + ".txt"
                (day_dir / name).write_text(f"# {url}\n" + text)
            return text
        except Exception as exc:  # noqa: BLE001 - report the last error upward
            last_err = exc
            time.sleep(pause * (attempt + 1))
    raise RuntimeError(f"failed to fetch {url}: {last_err}")
