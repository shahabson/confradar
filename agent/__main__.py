"""ConfRadar update agent v1 — community-feed sync into a review queue.

Usage:
  python -m agent run [--dry-run] [--only acl,ccs] [--offline DIR]
  python -m agent review

run: fetch feeds -> extract facts -> diff against the DB -> pending proposals.
     --dry-run   compute and print proposals without writing anything
     --only      restrict to specific venue slugs (comma-separated)
     --offline   read feeds from a local directory of cloned repos instead of
                 the network (see agent/http.py OFFLINE_MAP)
review: approve/reject pending proposals from the terminal.
"""
from __future__ import annotations

import argparse
import sys
from datetime import date, datetime, timezone
from pathlib import Path

import yaml
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db import engine
from app.models import AgentRun, Proposal
from app.queries import load_conferences

from agent import extract, http
from agent.apply import approve, reject
from agent.diff import build_drafts, confidence
from agent.pages import PageState, fetch_page
from agent.report import write_report
from agent.sources import ai_deadlines, anthology, arr, ccfddl, sec_deadlines
from agent.validate import validate_extraction

REGISTRY = yaml.safe_load((Path(__file__).parent / "registry.yaml").read_text())


def collect_facts(only: set[str] | None, errors: list[str]) -> list:
    feeds = REGISTRY["feeds"]
    venues: dict[str, dict] = REGISTRY["venues"]
    if only:
        venues = {s: k for s, k in venues.items() if s in only}
    facts = []
    feeds_ok = 0

    # per-venue feeds
    for slug, keys in venues.items():
        for feed, parser in (("ai_deadlines", ai_deadlines), ("ccfddl", ccfddl)):
            key = keys.get(feed)
            if not key:
                continue
            url = feeds[feed].format(key=key)
            try:
                facts.extend(parser.parse(http.fetch(url), slug, url))
                feeds_ok += 1
            except Exception as exc:  # noqa: BLE001
                errors.append(f"{feed}/{slug}: {exc}")

    # sec-deadlines: one file for all
    wanted = {keys["sec_deadlines"]: slug for slug, keys in venues.items()
              if keys.get("sec_deadlines")}
    if wanted:
        try:
            text = http.fetch(feeds["sec_deadlines"])
            facts.extend(sec_deadlines.parse(text, wanted, feeds["sec_deadlines"], date.today()))
            feeds_ok += 1
        except Exception as exc:  # noqa: BLE001
            errors.append(f"sec-deadlines: {exc}")

    # ARR dates (platform cycles + venue commitments)
    arr_slugs = REGISTRY.get("arr_venue_slugs", {})
    if only is None or "arr" in only or any(s in only for s in arr_slugs.values()):
        try:
            facts.extend(arr.parse(http.fetch(feeds["arr"]), arr_slugs))
            feeds_ok += 1
        except Exception as exc:  # noqa: BLE001
            errors.append(f"arr-dates: {exc}")

    # ACL Anthology: proceedings metadata + accepted counts (*ACL venues)
    anth = {s: cfg for s, cfg in REGISTRY.get("anthology", {}).items()
            if only is None or s in only}
    if anth:
        tmpl = REGISTRY["anthology_xml"]
        today = date.today()
        years = range(today.year - anthology.YEARS_BACK, today.year + 1)
        findings_xml: dict[int, str | None] = {}

        def _fetch_xml(collection: str) -> str | None:
            """One collection file; a 404 just means 'not ingested yet'."""
            try:
                # big files, and missing ones are routine: no snapshot, 1 try
                return http.fetch(tmpl.format(collection=collection),
                                  snapshot=False, retries=1, pause=0.5)
            except Exception as exc:  # noqa: BLE001
                if "404" not in str(exc):
                    errors.append(f"anthology/{collection}: {exc}")
                return None

        for slug, cfg in anth.items():
            for year in years:
                text = _fetch_xml(f"{year}.{cfg['code']}")
                if text is not None:
                    try:
                        if cfg.get("journal"):
                            facts.extend(anthology.parse_journal(text, slug, year, today))
                        else:
                            facts.extend(anthology.parse_collection(text, slug, year))
                        feeds_ok += 1
                    except Exception as exc:  # noqa: BLE001
                        errors.append(f"anthology/{slug}/{year}: {exc}")
                if cfg.get("findings"):
                    if year not in findings_xml:
                        findings_xml[year] = _fetch_xml(f"{year}.findings")
                    if findings_xml[year] is not None:
                        try:
                            facts.extend(anthology.parse_findings(
                                findings_xml[year], slug, year, cfg["code"]))
                        except Exception as exc:  # noqa: BLE001
                            errors.append(f"anthology-findings/{slug}/{year}: {exc}")

    return facts, feeds_ok


def collect_official(only: set[str] | None, conferences: dict, errors: list[str],
                     notes: list[str], force: bool) -> tuple[list, dict]:
    """Phase 4: read official pages, LLM-extract changed ones, validate hard."""
    stats = {"pages": 0, "unchanged": 0, "extracted": 0}
    pages_cfg: dict = REGISTRY.get("official", {})
    client = extract.get_client()
    if client is None:
        notes.append("official-page step skipped — CONFRADAR_ANTHROPIC_API_KEY not set "
                     "(feeds still checked)")
        return [], stats

    state = PageState()
    facts: list = []
    for slug, pages in pages_cfg.items():
        if only and slug not in only:
            continue
        conf = conferences.get(slug)
        acronym = conf.acronym if conf else slug.upper()
        for page in pages or []:
            url = page["url"]
            try:
                text = fetch_page(url, js=bool(page.get("js")))
            except Exception as exc:  # noqa: BLE001
                errors.append(f"official/{slug}: fetch {url}: {exc}")
                continue
            stats["pages"] += 1
            if not state.changed(url, text) and not force:
                stats["unchanged"] += 1
                continue
            try:
                raw = extract.extract_page(client, acronym, page.get("year"), text)
            except Exception as exc:  # noqa: BLE001
                errors.append(f"official/{slug}: extraction {url}: {exc}")
                continue
            cleaned, issues = validate_extraction(raw, text, date.today(), acronym)
            notes.extend(issues)
            if cleaned.get("notes"):
                notes.append(f"{acronym}: model notes: {cleaned['notes']}")
            facts.extend(extract.facts_from_extraction(cleaned, slug, page.get("year"), url))
            stats["extracted"] += 1
    state.save()
    return facts, stats


def cmd_run(args) -> int:
    if args.offline:
        http.set_offline(args.offline)
    only = set(args.only.split(",")) if args.only else None
    errors: list[str] = []
    notes: list[str] = []
    today = date.today()

    facts, feeds_ok = collect_facts(only, errors)

    with Session(engine) as session:
        conferences = {c.slug: c for c in load_conferences(session)}
        llm_stats: dict = {}
        if not args.no_llm:
            official_facts, llm_stats = collect_official(
                only, conferences, errors, notes, force=args.force_pages
            )
            facts.extend(official_facts)
        drafts = build_drafts(facts, conferences, today)

        pending = set(
            session.execute(
                select(Proposal.entity_ref, Proposal.field, Proposal.new_value)
                .where(Proposal.status == "pending")
            ).all()
        )
        fresh = [d for d in drafts if (d.entity_ref, d.field, d.new_value) not in pending]
        skipped = len(drafts) - len(fresh)

        report_rows = [
            {"context": d.context, "field": d.field, "old": d.old_value,
             "new": d.new_value, "confidence": confidence(d), "sources": d.sources,
             "evidence": d.evidence}
            for d in fresh
        ]

        if args.dry_run:
            run_id: int | str = "dry"
            print(f"[dry run] {len(fresh)} proposal(s) would be created "
                  f"({skipped} already pending):")
            for r in report_rows:
                print(f"  - {r['context']} {r['field']}: {r['old'] or '∅'} -> {r['new']} "
                      f"({', '.join(r['sources'])})")
        else:
            run = AgentRun(status="running", pages_fetched=feeds_ok)
            session.add(run)
            session.flush()
            for d in fresh:
                quote = f' · "{d.evidence[:220]}"' if d.evidence else ""
                session.add(Proposal(
                    run_id=run.id, entity_ref=d.entity_ref, field=d.field,
                    old_value=d.old_value, new_value=d.new_value,
                    confidence=confidence(d),
                    evidence_quote=f"{d.context} · sources: {', '.join(d.sources)}{quote}",
                    source_url=d.source_urls[0] if d.source_urls else None,
                ))
            run.finished_at = datetime.now(timezone.utc)
            run.status = "ok" if not errors else ("ok" if fresh or feeds_ok else "failed")
            run.pages_changed = len(fresh)
            run.proposals_created = len(fresh)
            session.commit()
            run_id = run.id

        summary = {"feeds_ok": feeds_ok, "facts": len(facts),
                   "proposals": len(fresh), "skipped_pending": skipped,
                   **{f"llm_{k}": v for k, v in llm_stats.items()}}
        path = write_report(run_id, summary, report_rows, errors, args.dry_run, notes)
        if not args.dry_run:
            with Session(engine) as s2:
                r2 = s2.get(AgentRun, run_id)
                r2.report_path = str(path)
                s2.commit()

    llm_line = (f" · pages: {llm_stats.get('pages', 0)} "
                f"({llm_stats.get('unchanged', 0)} unchanged, "
                f"{llm_stats.get('extracted', 0)} sent to LLM)") if llm_stats else ""
    print(f"feeds ok: {feeds_ok} · facts: {len(facts)} · new proposals: {len(fresh)}"
          f" · already pending: {skipped} · errors: {len(errors)}{llm_line}")
    for n in notes:
        print(f"  * {n}")
    for e in errors:
        print(f"  ! {e}", file=sys.stderr)
    print(f"report: {path}")
    return 0


def cmd_review(_args) -> int:
    with Session(engine) as session:
        pending = list(session.scalars(
            select(Proposal).where(Proposal.status == "pending").order_by(Proposal.id)
        ))
        if not pending:
            print("no pending proposals.")
            return 0
        for p in pending:
            print(f"\n#{p.id} {p.evidence_quote or p.entity_ref}")
            print(f"   {p.field}: {p.old_value or '∅'} -> {p.new_value}")
            print(f"   confidence {p.confidence} · {p.source_url}")
            answer = input("   [a]pprove / [r]eject / [s]kip / [q]uit > ").strip().lower()
            if answer == "a":
                approve(session, p)
                print("   approved.")
            elif answer == "r":
                reject(session, p)
                print("   rejected.")
            elif answer == "q":
                break
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(prog="agent")
    sub = parser.add_subparsers(dest="cmd", required=True)
    run = sub.add_parser("run", help="fetch feeds + official pages, create proposals")
    run.add_argument("--dry-run", action="store_true")
    run.add_argument("--only", help="comma-separated venue slugs")
    run.add_argument("--offline", help="read feeds from this local directory")
    run.add_argument("--no-llm", action="store_true",
                     help="skip the official-page LLM step")
    run.add_argument("--force-pages", action="store_true",
                     help="send pages to the LLM even if unchanged since last run")
    run.set_defaults(fn=cmd_run)
    review = sub.add_parser("review", help="review pending proposals in the terminal")
    review.set_defaults(fn=cmd_review)
    args = parser.parse_args()
    return args.fn(args)


if __name__ == "__main__":
    sys.exit(main())
