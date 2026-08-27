"""Export the CURRENT database back to data/seed/*.yaml.

Run after approving proposals or manual edits (`make export-seed`) so the seed
files never drift from the database — then `make seed` is always safe.
Output follows exactly the schema data/seed/README.md documents.
"""
from __future__ import annotations

import sys
from pathlib import Path

import yaml
from sqlalchemy.orm import Session

from app.db import engine as default_engine
from app.queries import load_conferences
from app.seed import SEED_DIR


def _cycle(c) -> dict:
    return {
        "name": c.name,
        "cycle_type": c.cycle_type,
        "abstract_deadline": c.abstract_deadline,
        "submission_deadline": c.submission_deadline,
        "notification": c.notification,
        "camera_ready": c.camera_ready,
        "commitment_deadline": c.commitment_deadline,
        "tz_label": c.tz_label,
        "cfp_url": c.cfp_url,
        "status": c.status,
        "source_url": c.source_url,
        "last_verified": c.last_verified,
    }


def export(engine=None, seed_dir: Path | None = None, verbose: bool = True) -> int:
    engine = engine or default_engine
    seed_dir = seed_dir or SEED_DIR
    seed_dir.mkdir(parents=True, exist_ok=True)
    count = 0
    with Session(engine) as session:
        for conf in load_conferences(session):
            doc = {
                "slug": conf.slug,
                "acronym": conf.acronym,
                "name": conf.name,
                "kind": conf.kind,
                "field_tags": list(conf.field_tags or []),
                "organizer": conf.organizer,
                "series_url": conf.series_url,
                "uses_arr": conf.uses_arr,
                "rankings": [
                    {"system": r.system, "value": r.value,
                     "system_edition": r.system_edition,
                     "retrieved_at": r.retrieved_at, "source_url": r.source_url}
                    for r in conf.rankings
                ],
                "editions": [
                    {
                        "label": e.label, "year": e.year,
                        "city": e.city, "country": e.country,
                        "start_date": e.start_date, "end_date": e.end_date,
                        "website_url": e.website_url, "status": e.status,
                        "proceedings_venue": e.proceedings_venue,
                        "proceedings_url": e.proceedings_url,
                        "proceedings_published_on": e.proceedings_published_on,
                        "acceptance": [
                            {"track": s.track, "submissions": s.submissions,
                             "accepted": s.accepted, "rate": s.rate,
                             "source_url": s.source_url,
                             **({"note": s.note} if s.note else {})}
                            for s in e.acceptance_stats
                        ],
                        "cycles": [_cycle(c) for c in e.cycles],
                    }
                    for e in conf.editions
                ],
                "cycles": [_cycle(c) for c in conf.cycles if c.edition_id is None],
                "sources": list(conf.sources or []),
                "notes": conf.notes,
            }
            path = seed_dir / f"{conf.slug}.yaml"
            path.write_text(yaml.safe_dump(doc, sort_keys=False, allow_unicode=True,
                                           default_flow_style=False))
            count += 1
    if verbose:
        print(f"exported {count} venues to {seed_dir}")
    return count


if __name__ == "__main__":
    sys.exit(0 if export() else 1)
