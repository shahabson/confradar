"""ConfRadar update agent v1 — community-feed sync into a review queue.

Usage:
  python -m agent run [--dry-run] [--only acl,ccs] [--offline DIR] [--no-verify]
  python -m agent review

run: fetch feeds -> extract facts -> diff against the DB -> pending proposals.
     --dry-run   compute and print proposals without writing anything
     --only      restrict to specific venue slugs (comma-separated)
     --offline   read feeds from a local directory of cloned repos instead of
                 the network (see agent/http.py OFFLINE_MAP)
     Every proposal is then checked against the venue's official page
     (agent/verify.py). Confirmed brand-new facts are applied on their own;
     everything else waits in the review queue, with the check's verdict.
     --no-verify skip that check; nothing is applied on its own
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

from app.config import settings
from app.db import engine
from app.models import AgentRun, Proposal
from app.queries import load_conferences

from agent import extract, http, verify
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
                     notes: list[str], force: bool, dry_run: bool = False
                     ) -> tuple[list, dict, dict[str, list[tuple[str, str]]]]:
    """Phase 4: read official pages, LLM-extract changed ones, validate hard.
    Also returns every fetched page's text per slug, for the verification step."""
    stats = {"pages": 0, "unchanged": 0, "extracted": 0}
    texts: dict[str, list[tuple[str, str]]] = {}
    pages_cfg: dict = REGISTRY.get("official", {})
    client = extract.get_client()
    if client is None:
        notes.append("official-page step skipped — CONFRADAR_ANTHROPIC_API_KEY not set "
                     "(feeds still checked)")
        return [], stats, texts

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
            texts.setdefault(slug, []).append((url, text))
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
            state.mark(url, text)  # only now: a failed extraction is retried next run
    if not dry_run:
        state.save()
    return facts, stats, texts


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
        page_texts: dict = {}
        if not args.no_llm:
            official_facts, llm_stats, page_texts = collect_official(
                only, conferences, errors, notes, force=args.force_pages,
                dry_run=args.dry_run,
            )
            facts.extend(official_facts)
        drafts = build_drafts(facts, conferences, today)
        # noise rules first (they also merge duplicate new cycles), so the
        # "already pending" check below compares like with like
        dropped: list = []
        drafts, rule_notes = verify.apply_rules(drafts, conferences, dropped)
        notes.extend(rule_notes)

        pending = {
            (p.entity_ref, p.field, p.new_value): p
            for p in session.scalars(select(Proposal).where(Proposal.status == "pending"))
        }
        # pending proposals from older runs that a rule now drops are wrong in
        # kind: reject them, so the queue only holds real questions
        stale = [pending.pop(d.key) for d in dropped if d.key in pending]
        if stale:
            notes.append(f"{len(stale)} older pending proposal(s) "
                         f"{'would be ' if args.dry_run else ''}rejected by the rules above")
        if stale and not args.dry_run:
            for p in stale:
                p.evidence_quote = f"Rejected by rule · {p.evidence_quote or ''}"
                reject(session, p)
        # ...and ones whose change is already in the database by another route
        done = [pending.pop(k) for k, p in list(pending.items())
                if verify.already_done(session, p)]
        if done:
            notes.append(f"{len(done)} pending proposal(s) {'would be ' if args.dry_run else ''}"
                         "closed: the change is already in the database")
        if done and not args.dry_run:
            for p in done:
                p.evidence_quote = f"Already in the database · {p.evidence_quote or ''}"
                reject(session, p)
        fresh = [d for d in drafts if d.key not in pending]
        # proposals still waiting from earlier runs are checked again too, so
        # the queue never keeps an old "not confirmed" verdict
        again = [d for d in drafts if d.key in pending]
        skipped = len(again)
        checked = fresh + again

        # second check: the official page, then the policy
        vclient = None if (args.no_llm or args.no_verify) else extract.get_client()
        verdicts = verify.verify_drafts(
            vclient, settings.verify_model or settings.extract_model,
            checked, conferences, page_texts, errors)
        decisions = [verify.decide(d, verdicts[i], settings.auto_apply_new,
                                   settings.auto_apply_changes)
                     for i, d in enumerate(checked)]
        if args.no_verify:
            decisions = ["review"] * len(checked)
        n_auto = decisions.count("auto")

        report_rows = [
            {"context": d.context, "field": d.field, "old": d.old_value,
             "new": d.new_value, "sources": d.sources,
             "confidence": verify.adjusted_confidence(confidence(d), verdicts[i]),
             "evidence": verify.annotation(d, verdicts[i]), "decision": decisions[i],
             "recheck": i >= len(fresh)}
            for i, d in enumerate(checked)
        ]

        if args.dry_run:
            run_id: int | str = "dry"
            print(f"[dry run] {len(fresh)} new + {skipped} already pending proposal(s) checked: "
                  f"{n_auto} would apply on their own, {len(checked) - n_auto} would wait:")
            for r in report_rows:
                tag = "auto  " if r["decision"] == "auto" else "review"
                if r["recheck"]:
                    tag += " (pending)"
                print(f"  [{tag}] {r['context']} {r['field']}: {r['old'] or '∅'} -> {r['new']}")
                print(f"           {r['evidence'][:300]}")
        else:
            run = AgentRun(status="running", pages_fetched=feeds_ok)
            session.add(run)
            session.flush()
            created = []
            for i, d in enumerate(fresh):
                p = Proposal(
                    run_id=run.id, entity_ref=d.entity_ref, field=d.field,
                    old_value=d.old_value, new_value=d.new_value,
                    confidence=report_rows[i]["confidence"],
                    evidence_quote=report_rows[i]["evidence"],
                    source_url=d.source_urls[0] if d.source_urls else None,
                )
                session.add(p)
                created.append((p, decisions[i]))
            for j, d in enumerate(again, start=len(fresh)):
                p = pending[d.key]                       # refresh its verdict
                p.confidence = report_rows[j]["confidence"]
                p.evidence_quote = report_rows[j]["evidence"]
                created.append((p, decisions[j]))
            run.finished_at = datetime.now(timezone.utc)
            run.status = "ok" if not errors else ("ok" if fresh or feeds_ok else "failed")
            run.pages_changed = len(fresh)
            run.proposals_created = len(fresh)
            session.commit()
            run_id = run.id
            n_auto = 0
            for p, decision in created:
                if decision != "auto":
                    continue
                try:
                    approve(session, p, actor="agent")
                    p.status = "auto_applied"
                    session.commit()
                    n_auto += 1
                except Exception as exc:  # noqa: BLE001 - leave it for a human
                    session.rollback()
                    notes.append(f"could not auto-apply {p.field} on {p.entity_ref}: {exc} "
                                 "(left in the review queue)")

        summary = {"feeds_ok": feeds_ok, "facts": len(facts),
                   "proposals": len(fresh), "skipped_pending": skipped,
                   "auto_applied": n_auto,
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
          f" ({n_auto} {'would be ' if args.dry_run else ''}applied on their own)"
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


def cmd_prune_tracks(args) -> int:
    """List (and with --apply, delete) cycles that belong to side tracks
    (short papers, workshops, PhD symposia, ...): the deadline table is for
    the main paper track only. Each deletion is written to the changelog."""
    from app.models import CfpCycle, ChangeLog

    from agent.validate import is_minor_track

    with Session(engine) as session:
        cycles = [c for c in session.scalars(select(CfpCycle).order_by(CfpCycle.id))
                  if is_minor_track(c.name)]
        if not cycles:
            print("no side-track cycles found.")
            return 0
        for c in cycles:
            print(f"  cycle:{c.id}  {c.conference.acronym} · {c.name} · "
                  f"submission {c.submission_deadline or '—'}")
        if not args.apply:
            print(f"{len(cycles)} side-track cycle(s). Re-run with --apply to delete them.")
            return 0
        for c in cycles:
            session.add(ChangeLog(
                entity_ref=f"cycle:{c.id}", field="deleted",
                old_value=f"{c.conference.acronym} · {c.name}", new_value=None,
                source_url=c.source_url, applied_by="ahmad"))
            session.delete(c)
        session.commit()
        print(f"deleted {len(cycles)} side-track cycle(s); logged in /changes.")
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
    run.add_argument("--no-verify", action="store_true",
                     help="skip the official-page check of proposals (nothing is auto-applied)")
    run.set_defaults(fn=cmd_run)
    review = sub.add_parser("review", help="review pending proposals in the terminal")
    review.set_defaults(fn=cmd_review)
    prune = sub.add_parser("prune-tracks",
                           help="list side-track cycles (workshops, short papers, ...); "
                                "--apply deletes them")
    prune.add_argument("--apply", action="store_true", help="actually delete them")
    prune.set_defaults(fn=cmd_prune_tracks)
    args = parser.parse_args()
    return args.fn(args)


if __name__ == "__main__":
    sys.exit(main())
