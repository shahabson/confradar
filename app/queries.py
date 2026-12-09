"""Shared read queries + serialization helpers used by the API and the pages."""
from __future__ import annotations

from datetime import date

from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from app.models import Conference, Edition

TRACK_PRIORITY = ["main", "research", "full-papers"]


def load_conferences(session: Session) -> list[Conference]:
    stmt = (
        select(Conference)
        .where(Conference.is_active.is_(True))
        .options(
            selectinload(Conference.cycles),
            selectinload(Conference.rankings),
            selectinload(Conference.editions).selectinload(Edition.cycles),
            selectinload(Conference.editions).selectinload(Edition.acceptance_stats),
        )
        .order_by(Conference.acronym)
    )
    return list(session.scalars(stmt).unique())


UNRANKED_VALUES = {"n", "unranked", "-", ""}  # feed notations for "no CORE rank"


def core_rank(conf: Conference) -> dict | None:
    snaps = [r for r in conf.rankings
             if r.system == "CORE" and (r.value or "").strip().lower() not in UNRANKED_VALUES]
    if not snaps:
        return None
    snap = snaps[-1]
    return {"system": snap.system, "value": snap.value, "edition": snap.system_edition,
            "source_url": snap.source_url}


def primary_track(conf: Conference) -> str | None:
    tracks = {s.track for e in conf.editions for s in e.acceptance_stats}
    for t in TRACK_PRIORITY:
        if t in tracks:
            return t
    return sorted(tracks)[0] if tracks else None


def latest_acceptance(conf: Conference) -> dict | None:
    track = primary_track(conf)
    if track is None:
        return None
    for edition in conf.editions:  # ordered year desc
        for stat in edition.acceptance_stats:
            if stat.track == track and stat.rate is not None:
                return {"edition": edition.label, "year": edition.year, "track": stat.track,
                        "rate": stat.rate, "submissions": stat.submissions, "accepted": stat.accepted}
    return None


def acceptance_series(conf: Conference) -> list[tuple[int, float]]:
    """(year, rate) for the primary track, ascending by year."""
    track = primary_track(conf)
    if track is None:
        return []
    pts = []
    for e in conf.editions:
        for s in e.acceptance_stats:
            if s.track == track and s.rate is not None:
                pts.append((e.year, s.rate))
    return sorted(pts)


def next_event(conf: Conference, today: date) -> Edition | None:
    """The edition the 'Event' column shows: soonest future, else announced, else latest."""
    future = [e for e in conf.editions if e.start_date and e.start_date >= today]
    if future:
        return min(future, key=lambda e: e.start_date)
    announced = [e for e in conf.editions if e.status in ("announced", "upcoming") and e.year >= today.year]
    if announced:
        return min(announced, key=lambda e: e.year)
    return conf.editions[0] if conf.editions else None


def row_state(conf: Conference, today: date) -> dict | None:
    """Fallback chip when there is no future author-action deadline."""
    rolling = [
        c for c in conf.cycles
        if c.cycle_type == "journal_rolling" and c.status == "open" and not c.submission_deadline
    ]
    if rolling:
        return {"text": "rolling · monthly", "date": None, "cycle": rolling[0].name}
    notif = [
        (c.notification, c) for c in conf.cycles
        if c.notification and c.notification >= today
    ]
    if notif:
        d, c = min(notif, key=lambda t: t[0])
        return {"text": "decisions", "date": d, "cycle": c.name}
    ev = next_event(conf, today)
    if ev is not None and ev.start_date and ev.start_date >= today:
        return {"text": "conference", "date": ev.start_date, "cycle": None}
    return {"text": "no open calls", "date": None, "cycle": None}
