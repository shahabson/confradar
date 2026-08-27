"""FastAPI application: server-rendered pages + JSON API."""
from __future__ import annotations

from datetime import date
from pathlib import Path

from fastapi import Depends, FastAPI, HTTPException, Query
from fastapi.staticfiles import StaticFiles
from sqlalchemy.orm import Session

from app.db import get_session
from app.deadlines import next_deadline, upcoming_deadlines
from app.models import CfpCycle, Conference
from app.admin import router as admin_router
from app.pages import router as pages_router
from app.queries import core_rank as _rank
from app.queries import latest_acceptance as _latest_acceptance
from app.queries import load_conferences as _load_conferences

app = FastAPI(title="ConfRadar", version="0.2.0")
app.mount("/static", StaticFiles(directory=str(Path(__file__).resolve().parent / "static")), name="static")
app.include_router(pages_router)
app.include_router(admin_router)


def _cycle_dict(cycle: CfpCycle) -> dict:
    return {
        "name": cycle.name,
        "cycle_type": cycle.cycle_type,
        "abstract_deadline": cycle.abstract_deadline,
        "submission_deadline": cycle.submission_deadline,
        "notification": cycle.notification,
        "camera_ready": cycle.camera_ready,
        "commitment_deadline": cycle.commitment_deadline,
        "tz": cycle.tz_label,
        "status": cycle.status,
        "cfp_url": cycle.cfp_url,
        "source_url": cycle.source_url,
        "last_verified": cycle.last_verified,
    }


@app.get("/healthz")
def healthz() -> dict:
    return {"status": "ok"}


@app.get("/api/conferences")
def list_conferences(
    session: Session = Depends(get_session),
    field: str | None = Query(default=None, description="filter by field tag, e.g. NLP or SEC"),
    rank: str | None = Query(default=None, description="filter by CORE rank, e.g. A*"),
) -> list[dict]:
    today = date.today()
    out = []
    for conf in _load_conferences(session):
        core = _rank(conf)
        if field and field not in (conf.field_tags or []):
            continue
        if rank and (core is None or core["value"] != rank):
            continue
        out.append(
            {
                "slug": conf.slug,
                "acronym": conf.acronym,
                "name": conf.name,
                "kind": conf.kind,
                "field_tags": conf.field_tags,
                "uses_arr": conf.uses_arr,
                "series_url": conf.series_url,
                "core_rank": core,
                "next_deadline": next_deadline(conf, today),
                "latest_acceptance": _latest_acceptance(conf),
                "editions_count": len(conf.editions),
            }
        )
    return out


@app.get("/api/conferences/{slug}")
def conference_detail(slug: str, session: Session = Depends(get_session)) -> dict:
    confs = {c.slug: c for c in _load_conferences(session)}
    conf = confs.get(slug)
    if conf is None:
        raise HTTPException(status_code=404, detail=f"unknown conference: {slug}")
    today = date.today()
    return {
        "slug": conf.slug,
        "acronym": conf.acronym,
        "name": conf.name,
        "kind": conf.kind,
        "field_tags": conf.field_tags,
        "organizer": conf.organizer,
        "series_url": conf.series_url,
        "uses_arr": conf.uses_arr,
        "rankings": [
            {
                "system": r.system,
                "value": r.value,
                "edition": r.system_edition,
                "source_url": r.source_url,
            }
            for r in conf.rankings
        ],
        "next_deadline": next_deadline(conf, today),
        "platform_cycles": [_cycle_dict(c) for c in conf.cycles if c.edition_id is None],
        "editions": [
            {
                "label": e.label,
                "year": e.year,
                "city": e.city,
                "country": e.country,
                "start_date": e.start_date,
                "end_date": e.end_date,
                "status": e.status,
                "website_url": e.website_url,
                "proceedings_venue": e.proceedings_venue,
                "proceedings_url": e.proceedings_url,
                "proceedings_published_on": e.proceedings_published_on,
                "acceptance": [
                    {
                        "track": s.track,
                        "submissions": s.submissions,
                        "accepted": s.accepted,
                        "rate": s.rate,
                        "source_url": s.source_url,
                    }
                    for s in e.acceptance_stats
                ],
                "cycles": [_cycle_dict(c) for c in e.cycles],
            }
            for e in conf.editions
        ],
        "notes": conf.notes,
        "sources": conf.sources,
    }


@app.get("/api/deadlines")
def deadlines(
    session: Session = Depends(get_session),
    within_days: int | None = Query(default=None, ge=1, le=365),
) -> list[dict]:
    return upcoming_deadlines(_load_conferences(session), date.today(), within_days)
