"""Per-run markdown report, stored under data/reports/."""
from __future__ import annotations

from datetime import date, datetime
from pathlib import Path

from app.config import REPO_ROOT

REPORT_DIR = REPO_ROOT / "data" / "reports"


def write_report(run_id: int | str, summary: dict, proposals: list[dict],
                 errors: list[str], dry_run: bool, notes: list[str] | None = None) -> Path:
    REPORT_DIR.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y-%m-%d-%H%M%S")  # unique per run, no overwrites
    path = REPORT_DIR / f"run-{run_id}-{stamp}.md"
    lines = [
        f"# ConfRadar agent run {run_id} — {date.today().isoformat()}"
        + (" (dry run)" if dry_run else ""),
        "",
        f"- feeds fetched: {summary.get('feeds_ok', 0)} ok, {len(errors)} failed",
        f"- facts extracted: {summary.get('facts', 0)}",
        f"- proposals: {summary.get('proposals', 0)} new "
        f"({summary.get('auto_applied', 0)} applied on their own after the official-page check), "
        f"{summary.get('skipped_pending', 0)} already pending",
        f"- official pages: {summary.get('llm_pages', 0)} fetched, "
        f"{summary.get('llm_unchanged', 0)} unchanged, "
        f"{summary.get('llm_extracted', 0)} sent to the LLM",
        "",
    ]
    if proposals:
        lines.append("## Proposals")
        lines.append("")
        for p in proposals:
            quote = f" — {p['evidence'][:300]}" if p.get("evidence") else ""
            tag = "[auto] " if p.get("decision") == "auto" else ""
            lines.append(
                f"- {tag}**{p['context']}** — `{p['field']}`: "
                f"{p['old'] or '∅'} → **{p['new']}** "
                f"(confidence {p['confidence']}, sources: {', '.join(p['sources'])}){quote}"
            )
        lines.append("")
    if notes:
        lines.append("## Notes")
        lines.append("")
        lines.extend(f"- {n}" for n in notes)
        lines.append("")
    if errors:
        lines.append("## Errors")
        lines.append("")
        for e in errors:
            lines.append(f"- {e}")
        lines.append("")
    lines.append("Review at /admin (or `python -m agent review`).")
    path.write_text("\n".join(lines))
    return path
