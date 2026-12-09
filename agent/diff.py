"""Compare normalized feed facts against the database -> proposal drafts.

Policy (action-plan §6): feeds only PROPOSE — nothing is applied without review.
Multiple feeds agreeing on the same change merge into one proposal with higher
confidence. Historical noise is filtered: only facts that still matter (recent
or future dates, current/future editions) become proposals.
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import date, timedelta

from app.models import CfpCycle, Conference, Edition

from agent.facts import CYCLE_FIELDS, Fact

STALE_AFTER = timedelta(days=45)
MATCH_WINDOW = timedelta(days=45)


@dataclass
class Draft:
    entity_ref: str
    field: str
    old_value: str | None
    new_value: str
    context: str                      # human context for the review queue
    sources: list[str] = field(default_factory=list)
    source_urls: list[str] = field(default_factory=list)
    evidence: str | None = None       # verbatim page quote (official sources)
    slug: str | None = None           # conference slug (set by build_drafts)
    flags: list[str] = field(default_factory=list)  # reasons a human must look

    @property
    def key(self) -> tuple:
        return (self.entity_ref, self.field, self.new_value)


def _iso(d: date | None) -> str | None:
    return d.isoformat() if d else None


def _relevant(fact: Fact, today: date) -> bool:
    if fact.kind == "rank":
        return True
    if fact.kind in ("proceedings", "stat", "journal_volume"):
        # proceedings/accepted facts describe PAST editions by nature — keep a
        # small recency window so ancient editions don't churn
        return fact.year is not None and today.year - 2 <= fact.year <= today.year + 1
    if fact.year is not None and fact.year < today.year:
        return False
    dates = [v for v in fact.data.values() if isinstance(v, date)]
    return any(d >= today - STALE_AFTER for d in dates) or (
        fact.kind == "edition" and fact.year is not None and fact.year >= today.year
    )


def _edition_for(conf: Conference, year: int | None) -> Edition | None:
    if year is None:
        return None
    for e in conf.editions:
        if e.year == year:
            return e
    return None


def _candidate_cycles(conf: Conference, edition: Edition | None) -> list[CfpCycle]:
    cands = list(edition.cycles) if edition is not None else []
    cands += [c for c in conf.cycles if c.edition_id is None]
    return cands


def _match_cycle(fact: Fact, cands: list[CfpCycle]) -> CfpCycle | None:
    fsub = fact.data.get("submission_deadline")
    fabs = fact.data.get("abstract_deadline")
    fcom = fact.data.get("commitment_deadline")
    best: tuple[timedelta, CfpCycle] | None = None
    for c in cands:
        # submission proximity is the primary signal; abstract, then commitment,
        # only as fallbacks — commitment dates are SHARED across ARR cycles and
        # would otherwise cross-match cycles.
        if fsub and c.submission_deadline:
            d = abs(fsub - c.submission_deadline)
        elif fabs and c.abstract_deadline:
            d = abs(fabs - c.abstract_deadline)
        elif fcom and c.commitment_deadline:
            d = abs(fcom - c.commitment_deadline)
        else:
            continue
        if d <= MATCH_WINDOW and (best is None or d < best[0]):
            best = (d, c)
    return best[1] if best else None


def _cycle_drafts(fact: Fact, conf: Conference, cycle: CfpCycle, today: date) -> list[Draft]:
    out = []
    ctx = f"{conf.acronym} · {cycle.name}"
    for f in CYCLE_FIELDS:
        new = fact.data.get(f)
        if not isinstance(new, date):
            continue
        old = getattr(cycle, f)
        if old == new:
            continue
        if old is not None and old < today - STALE_AFTER and new < today - STALE_AFTER:
            continue  # both historical — noise
        out.append(Draft(
            entity_ref=f"cycle:{cycle.id}", field=f,
            old_value=_iso(old), new_value=new.isoformat(),
            context=ctx, sources=[fact.source], source_urls=[fact.source_url],
            evidence=(fact.data.get("evidence") or {}).get(f),
        ))
    return out


def _edition_drafts(fact: Fact, conf: Conference, edition: Edition, today: date) -> list[Draft]:
    out = []
    ctx = f"{conf.acronym} · {edition.label}"
    for f in ("start_date", "end_date"):
        new = fact.data.get(f)
        if not isinstance(new, date) or new < today:
            continue
        old = getattr(edition, f)
        if old == new:
            continue
        out.append(Draft(
            entity_ref=f"edition:{edition.id}", field=f,
            old_value=_iso(old), new_value=new.isoformat(),
            context=ctx, sources=[fact.source], source_urls=[fact.source_url],
        ))
    if fact.data.get("city") and edition.city is None:
        out.append(Draft(
            entity_ref=f"edition:{edition.id}", field="city",
            old_value=None, new_value=str(fact.data["city"]),
            context=ctx, sources=[fact.source], source_urls=[fact.source_url],
        ))
    return out


PROCEEDINGS_FIELDS = ("proceedings_url", "proceedings_venue", "proceedings_published_on")


def _proceedings_drafts(fact: Fact, conf: Conference, edition: Edition) -> list[Draft]:
    out = []
    ctx = f"{conf.acronym} · {edition.label} · proceedings"
    for f in PROCEEDINGS_FIELDS:
        new = fact.data.get(f)
        if new is None:
            continue
        old = getattr(edition, f)
        if f == "proceedings_url" and old and "aclanthology.org" in str(old):
            continue  # an existing Anthology link (event or volume page) is fine
        if f == "proceedings_published_on":
            # both sides are month-grain in practice — same month = no change
            if old is not None and isinstance(new, date) and (old.year, old.month) == (new.year, new.month):
                continue
            new_s, old_s = new.isoformat(), _iso(old)
        else:
            new_s = str(new).rstrip("/")
            old_s = str(old).rstrip("/") if old else None
            if old_s == new_s:
                continue
        if old_s == new_s:
            continue
        out.append(Draft(
            entity_ref=f"edition:{edition.id}", field=f,
            old_value=old_s, new_value=new_s,
            context=ctx, sources=[fact.source], source_urls=[fact.source_url],
        ))
    return out


def _stat_draft(fact: Fact, conf: Conference, edition: Edition) -> Draft | None:
    track = fact.data.get("track") or "main"
    accepted = fact.data.get("accepted")
    if not isinstance(accepted, int) or accepted <= 0:
        return None
    ctx = f"{conf.acronym} · {edition.label} · {track} accepted"
    stat = next((s for s in edition.acceptance_stats if s.track == track), None)
    if stat is None:
        payload = {"track": track, "accepted": accepted, "note": fact.data.get("note")}
        return Draft(
            entity_ref=f"edition:{edition.id}", field="new_stat",
            old_value=None, new_value=json.dumps(payload, sort_keys=True),
            context=ctx, sources=[fact.source], source_urls=[fact.source_url],
        )
    if stat.accepted == accepted:
        return None
    if stat.accepted is not None and abs(accepted - stat.accepted) <= max(3, 0.03 * stat.accepted):
        # papers *published* in the Anthology run a touch below papers
        # *accepted* (withdrawals) — a small drift is expected, not an error
        return None
    return Draft(
        entity_ref=f"stat:{stat.id}", field="accepted",
        old_value=str(stat.accepted) if stat.accepted is not None else None,
        new_value=str(accepted),
        context=ctx, sources=[fact.source], source_urls=[fact.source_url],
        evidence=fact.data.get("note"),
    )


def _new_journal_edition_draft(fact: Fact, conf: Conference, today: date) -> Draft:
    """A journal volume-year with no edition row yet: one proposal creating the
    edition (volume link included) and, for completed years, its article count."""
    jvol = fact.data.get("journal_volume")
    label = f"{conf.acronym} {fact.year}" + (f" (Vol. {jvol})" if jvol else "")
    payload: dict = {
        "label": label, "year": fact.year,
        "status": "completed" if fact.year < today.year else "upcoming",
        "proceedings_url": fact.data.get("proceedings_url"),
        "proceedings_venue": fact.data.get("proceedings_venue"),
    }
    if fact.data.get("accepted"):
        payload["stat"] = {"track": fact.data.get("track", "articles"),
                           "accepted": fact.data["accepted"],
                           "note": fact.data.get("note")}
    return Draft(
        entity_ref=f"conference:{conf.id}", field="new_edition",
        old_value=None, new_value=json.dumps(payload, sort_keys=True),
        context=f"{conf.acronym} · new volume {fact.year}",
        sources=[fact.source], source_urls=[fact.source_url],
    )


def _cycle_name(label: str, year: int | None) -> str:
    """'January 2027 cycle' stays as is; 'main' becomes 'main (year 2027)'."""
    if year is None or str(year) in label:
        return label
    return f"{label} (year {year})"


def _new_cycle_draft(fact: Fact, conf: Conference, edition: Edition | None) -> Draft | None:
    dates = {f: _iso(fact.data.get(f)) for f in CYCLE_FIELDS if isinstance(fact.data.get(f), date)}
    if not dates:
        return None
    payload = {
        "edition_id": edition.id if edition else None,
        "name": _cycle_name(fact.data.get("label", "cycle"), fact.year),
        "cycle_type": "direct",
        "tz_label": fact.data.get("tz", "AoE"),
        "cfp_url": fact.source_url,
        "status": "announced",
        **dates,
    }
    where = edition.label if edition else conf.acronym
    return Draft(
        entity_ref=f"conference:{conf.id}", field="new_cycle",
        old_value=None, new_value=json.dumps(payload, sort_keys=True),
        context=f"{conf.acronym} · new cycle for {where}",
        sources=[fact.source], source_urls=[fact.source_url],
    )


def _new_edition_draft(fact: Fact, conf: Conference) -> Draft:
    payload = {
        "label": f"{conf.acronym} {fact.year}",
        "year": fact.year,
        "city": fact.data.get("city"),
        "country": fact.data.get("country"),
        "start_date": _iso(fact.data.get("start_date")),
        "end_date": _iso(fact.data.get("end_date")),
        "website_url": fact.data.get("website"),
        "status": "announced",
    }
    return Draft(
        entity_ref=f"conference:{conf.id}", field="new_edition",
        old_value=None, new_value=json.dumps(payload, sort_keys=True),
        context=f"{conf.acronym} · new edition {fact.year}",
        sources=[fact.source], source_urls=[fact.source_url],
    )


def build_drafts(facts: list[Fact], conferences: dict[str, Conference], today: date) -> list[Draft]:
    drafts: list[Draft] = []
    for fact in facts:
        conf = conferences.get(fact.slug)
        if conf is None or not _relevant(fact, today):
            continue
        n0 = len(drafts)
        if fact.kind == "rank":
            snaps = [r for r in conf.rankings if r.system == "CORE"]
            current = snaps[-1].value if snaps else None
            new = fact.data.get("core")
            if new and str(new).strip().lower() in ("n", "unranked", "-"):
                continue  # feed notation for "not ranked by CORE" — never a proposal
            if new and new != current:
                drafts.append(Draft(
                    entity_ref=f"conference:{conf.id}", field="core_rank",
                    old_value=current, new_value=new,
                    context=f"{conf.acronym} · CORE rank",
                    sources=[fact.source], source_urls=[fact.source_url],
                ))
        elif fact.kind == "edition":
            edition = _edition_for(conf, fact.year)
            if edition is None:
                drafts.append(_new_edition_draft(fact, conf))
            else:
                drafts.extend(_edition_drafts(fact, conf, edition, today))
        elif fact.kind == "proceedings":
            edition = _edition_for(conf, fact.year)
            if edition is not None:
                drafts.extend(_proceedings_drafts(fact, conf, edition))
        elif fact.kind == "stat":
            edition = _edition_for(conf, fact.year)
            if edition is not None:
                d = _stat_draft(fact, conf, edition)
                if d is not None:
                    drafts.append(d)
        elif fact.kind == "journal_volume":
            edition = _edition_for(conf, fact.year)
            if edition is None:
                drafts.append(_new_journal_edition_draft(fact, conf, today))
            else:
                drafts.extend(_proceedings_drafts(fact, conf, edition))
                if fact.data.get("accepted"):
                    d = _stat_draft(fact, conf, edition)
                    if d is not None:
                        drafts.append(d)
        elif fact.kind == "cycle":
            edition = _edition_for(conf, fact.year)
            cycle = _match_cycle(fact, _candidate_cycles(conf, edition))
            if cycle is not None:
                drafts.extend(_cycle_drafts(fact, conf, cycle, today))
            else:
                d = _new_cycle_draft(fact, conf, edition)
                if d is not None:
                    drafts.append(d)
        for d in drafts[n0:]:
            d.slug = conf.slug
    return merge(drafts)


def merge(drafts: list[Draft]) -> list[Draft]:
    """Corroboration: same (entity, field, new value) from several feeds -> one draft."""
    by_key: dict[tuple, Draft] = {}
    for d in drafts:
        if d.key in by_key:
            kept = by_key[d.key]
            for s, u in zip(d.sources, d.source_urls):
                if s not in kept.sources:
                    kept.sources.append(s)
                    kept.source_urls.append(u)
            if kept.evidence is None:
                kept.evidence = d.evidence
        else:
            by_key[d.key] = d
    return list(by_key.values())


def confidence(d: Draft) -> float:
    base = 0.6 + 0.15 * (len(d.sources) - 1)
    if any(s.startswith("official") for s in d.sources):
        base += 0.2  # the venue's own page beats community feeds
    return round(min(0.95, base), 2)
