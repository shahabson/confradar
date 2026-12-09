"""Approving / rejecting proposals. Approval writes the change + a ChangeLog row."""
from __future__ import annotations

import json
from datetime import date, datetime, timezone

from sqlalchemy.orm import Session

from app.models import (
    AcceptanceStat,
    CfpCycle,
    ChangeLog,
    Conference,
    Edition,
    Proposal,
    RankingSnapshot,
)

from agent.facts import CYCLE_FIELDS


def _url(value):
    """Only http(s) links are stored; anything else (javascript:, data:, junk)
    from a feed or the LLM is dropped."""
    v = str(value or "").strip()
    return v if v.startswith(("http://", "https://")) else None


def _log(session: Session, p: Proposal, actor: str) -> None:
    session.add(ChangeLog(
        entity_ref=p.entity_ref, field=p.field,
        old_value=p.old_value, new_value=p.new_value,
        source_url=p.source_url, applied_by=actor,
    ))


def approve(session: Session, proposal: Proposal, actor: str = "ahmad") -> None:
    kind, _, ident = proposal.entity_ref.partition(":")
    today = date.today()

    if kind == "cycle":
        cycle = session.get(CfpCycle, int(ident))
        if cycle is None:
            raise ValueError(f"cycle {ident} no longer exists")
        if proposal.field not in CYCLE_FIELDS:
            raise ValueError(f"unexpected cycle field {proposal.field}")
        setattr(cycle, proposal.field, date.fromisoformat(proposal.new_value))
        cycle.last_verified = today
        if _url(proposal.source_url):
            cycle.source_url = _url(proposal.source_url)

    elif kind == "edition":
        edition = session.get(Edition, int(ident))
        if edition is None:
            raise ValueError(f"edition {ident} no longer exists")
        if proposal.field in ("start_date", "end_date", "proceedings_published_on"):
            setattr(edition, proposal.field, date.fromisoformat(proposal.new_value))
        elif proposal.field == "proceedings_url":
            if not _url(proposal.new_value):
                raise ValueError(f"not an http(s) URL: {proposal.new_value!r}")
            edition.proceedings_url = _url(proposal.new_value)
        elif proposal.field in ("city", "proceedings_venue"):
            setattr(edition, proposal.field, proposal.new_value)
        elif proposal.field == "new_stat":
            payload = json.loads(proposal.new_value)
            session.add(AcceptanceStat(
                edition=edition, track=payload["track"],
                accepted=int(payload["accepted"]), submissions=None, rate=None,
                source_url=_url(proposal.source_url), note=payload.get("note"),
            ))
        else:
            raise ValueError(f"unexpected edition field {proposal.field}")

    elif kind == "stat":
        stat = session.get(AcceptanceStat, int(ident))
        if stat is None:
            raise ValueError(f"acceptance stat {ident} no longer exists")
        if proposal.field != "accepted":
            raise ValueError(f"unexpected stat field {proposal.field}")
        stat.accepted = int(proposal.new_value)
        if stat.submissions:
            stat.rate = round(stat.accepted / stat.submissions * 100, 1)
        if _url(proposal.source_url):
            stat.source_url = _url(proposal.source_url)

    elif kind == "conference":
        conf = session.get(Conference, int(ident))
        if conf is None:
            raise ValueError(f"conference {ident} no longer exists")
        if proposal.field == "core_rank":
            session.add(RankingSnapshot(
                conference=conf, system="CORE", value=proposal.new_value,
                system_edition=f"community feeds {today.year}",
                retrieved_at=today, source_url=_url(proposal.source_url),
            ))
        elif proposal.field == "new_cycle":
            payload = json.loads(proposal.new_value)
            session.add(CfpCycle(
                conference=conf,
                edition_id=payload.get("edition_id"),
                name=payload.get("name", "new cycle"),
                cycle_type=payload.get("cycle_type", "direct"),
                tz_label=payload.get("tz_label", "AoE"),
                cfp_url=_url(payload.get("cfp_url")),
                status=payload.get("status", "announced"),
                source_url=_url(proposal.source_url),
                last_verified=today,
                **{f: date.fromisoformat(payload[f]) for f in CYCLE_FIELDS if payload.get(f)},
            ))
        elif proposal.field == "new_edition":
            payload = json.loads(proposal.new_value)
            new_ed = Edition(
                conference=conf,
                label=payload["label"], year=int(payload["year"]),
                city=payload.get("city"), country=payload.get("country"),
                start_date=date.fromisoformat(payload["start_date"]) if payload.get("start_date") else None,
                end_date=date.fromisoformat(payload["end_date"]) if payload.get("end_date") else None,
                website_url=_url(payload.get("website_url")),
                proceedings_url=_url(payload.get("proceedings_url")),
                proceedings_venue=payload.get("proceedings_venue"),
                proceedings_published_on=date.fromisoformat(payload["proceedings_published_on"]) if payload.get("proceedings_published_on") else None,
                status=payload.get("status", "announced"),
            )
            session.add(new_ed)
            st = payload.get("stat")
            if st:  # journal volumes bundle their article count
                session.add(AcceptanceStat(
                    edition=new_ed, track=st.get("track", "articles"),
                    accepted=int(st["accepted"]), submissions=None, rate=None,
                    source_url=_url(proposal.source_url), note=st.get("note"),
                ))
        else:
            raise ValueError(f"unexpected conference field {proposal.field}")
    else:
        raise ValueError(f"unknown entity_ref {proposal.entity_ref}")

    proposal.status = "approved"
    proposal.decided_at = datetime.now(timezone.utc)
    _log(session, proposal, actor)
    session.commit()


def reject(session: Session, proposal: Proposal) -> None:
    proposal.status = "rejected"
    proposal.decided_at = datetime.now(timezone.utc)
    session.commit()
