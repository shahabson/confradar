"""Load data/seed/*.yaml into the database (full, idempotent reload).

Usage: python -m app.seed [--db-url sqlite:///path]  (default: settings.db_url)

Each YAML file may contain multiple documents (separated by ---); each document
is one venue following the schema in data/seed/README.md.
"""
from __future__ import annotations

import sys
from datetime import date, datetime
from pathlib import Path

import yaml
from sqlalchemy import create_engine, delete
from sqlalchemy.orm import Session

from app.config import REPO_ROOT
from app.db import engine as default_engine
from app.models import (
    AcceptanceStat,
    Base,
    CfpCycle,
    ChangeLog,
    Conference,
    Edition,
    Proposal,
    RankingSnapshot,
)

SEED_DIR = REPO_ROOT / "data" / "seed"


def _d(value) -> date | None:
    """Coerce YAML value to date (PyYAML already parses ISO dates; accept strings too)."""
    if value is None or value == "":
        return None
    if isinstance(value, date):
        return value
    if isinstance(value, datetime):
        return value.date()
    return date.fromisoformat(str(value))


def _cycle(doc: dict, conference: Conference, edition: Edition | None) -> CfpCycle:
    return CfpCycle(
        conference=conference,
        edition=edition,
        name=str(doc.get("name") or "Main track"),
        cycle_type=doc.get("cycle_type") or "direct",
        abstract_deadline=_d(doc.get("abstract_deadline")),
        submission_deadline=_d(doc.get("submission_deadline")),
        notification=_d(doc.get("notification")),
        camera_ready=_d(doc.get("camera_ready")),
        commitment_deadline=_d(doc.get("commitment_deadline")),
        tz_label=doc.get("tz_label") or "AoE",
        cfp_url=doc.get("cfp_url"),
        status=doc.get("status") or "announced",
        source_url=doc.get("source_url"),
        last_verified=_d(doc.get("last_verified")),
    )


def load_document(session: Session, doc: dict) -> Conference:
    conf = Conference(
        slug=doc["slug"],
        acronym=doc["acronym"],
        name=doc["name"],
        kind=doc.get("kind") or "conference",
        field_tags=doc.get("field_tags") or [],
        organizer=doc.get("organizer"),
        series_url=doc.get("series_url"),
        uses_arr=bool(doc.get("uses_arr")),
        notes=doc.get("notes"),
        sources=doc.get("sources") or [],
    )
    session.add(conf)

    for r in doc.get("rankings") or []:
        session.add(
            RankingSnapshot(
                conference=conf,
                system=r["system"],
                value=str(r["value"]),
                system_edition=r.get("system_edition"),
                retrieved_at=_d(r.get("retrieved_at")) or date.today(),
                source_url=r.get("source_url"),
            )
        )

    for e in doc.get("editions") or []:
        edition = Edition(
            conference=conf,
            label=e["label"],
            year=int(e["year"]),
            city=e.get("city"),
            country=e.get("country"),
            start_date=_d(e.get("start_date")),
            end_date=_d(e.get("end_date")),
            website_url=e.get("website_url"),
            status=e.get("status") or "announced",
            proceedings_venue=e.get("proceedings_venue"),
            proceedings_url=e.get("proceedings_url"),
            proceedings_published_on=_d(e.get("proceedings_published_on")),
        )
        session.add(edition)
        for s in e.get("acceptance") or []:
            submissions = s.get("submissions")
            accepted = s.get("accepted")
            rate = s.get("rate")
            if rate is None and submissions and accepted:
                rate = round(100.0 * accepted / submissions, 1)
            session.add(
                AcceptanceStat(
                    edition=edition,
                    track=s.get("track") or "main",
                    submissions=submissions,
                    accepted=accepted,
                    rate=rate,
                    source_url=s.get("source_url"),
                    note=s.get("note"),
                )
            )
        for c in e.get("cycles") or []:
            session.add(_cycle(c, conf, edition))

    # top-level cycles: platform/journal cycles not tied to a single edition
    for c in doc.get("cycles") or []:
        session.add(_cycle(c, conf, None))

    return conf


def seed(engine=None, seed_dir: Path | None = None, verbose: bool = True) -> dict:
    engine = engine or default_engine
    seed_dir = seed_dir or SEED_DIR
    Base.metadata.create_all(engine)  # no-op when Alembic already created tables

    files = sorted(seed_dir.glob("*.yaml"))
    if not files:
        raise SystemExit(f"no seed files found in {seed_dir}")

    with Session(engine) as session:
        # Full reload: children first (FK order), then conferences.
        for table in (AcceptanceStat, CfpCycle, Edition, RankingSnapshot, Conference):
            session.execute(delete(table))
        counts = {"conferences": 0, "editions": 0, "cycles": 0, "stats": 0}
        for path in files:
            for doc in yaml.safe_load_all(path.read_text()):
                if not doc:
                    continue
                load_document(session, doc)
                counts["conferences"] += 1
        session.commit()
        counts["editions"] = session.query(Edition).count()
        counts["cycles"] = session.query(CfpCycle).count()
        counts["stats"] = session.query(AcceptanceStat).count()
    if verbose:
        print(f"seeded from {seed_dir}: {counts}")
    return counts


if __name__ == "__main__":
    if "--db-url" in sys.argv:
        url = sys.argv[sys.argv.index("--db-url") + 1]
        seed(engine=create_engine(url))
    else:
        seed()
