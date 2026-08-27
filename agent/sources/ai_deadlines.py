"""huggingface/ai-deadlines: one YAML file per venue, one entry per year."""
from __future__ import annotations

import yaml

from agent.facts import Fact, normalize_tz, parse_dt, split_place

TYPE_MAP = {
    "abstract": "abstract_deadline",
    "paper": "submission_deadline",
    "commitment_deadline": "commitment_deadline",
    "notification": "notification",
    "camera_ready": "camera_ready",
}

SOURCE = "ai-deadlines"


def parse(text: str, slug: str, feed_url: str) -> list[Fact]:
    facts: list[Fact] = []
    for entry in yaml.safe_load(text) or []:
        year = entry.get("year")
        if not year:
            continue
        link = entry.get("link") or feed_url
        cycle: dict = {"label": f"{entry.get('title', slug)} {year}"}
        tz = "AoE"
        for dl in entry.get("deadlines") or []:
            field = TYPE_MAP.get(dl.get("type"))
            if field and field not in cycle:
                d = parse_dt(dl.get("date"))
                if d:
                    cycle[field] = d
                    tz = normalize_tz(dl.get("timezone"))
        cycle["tz"] = tz
        if any(k in cycle for k in TYPE_MAP.values()):
            facts.append(Fact(slug=slug, kind="cycle", source=SOURCE,
                              source_url=link, year=int(year), data=cycle))

        start = parse_dt(entry.get("start"))
        end = parse_dt(entry.get("end"))
        city, country = split_place(entry.get("place") or entry.get("venue"))
        if start or city:
            facts.append(Fact(slug=slug, kind="edition", source=SOURCE,
                              source_url=link, year=int(year),
                              data={"start_date": start, "end_date": end,
                                    "city": city, "country": country,
                                    "website": entry.get("link")}))
    return facts
