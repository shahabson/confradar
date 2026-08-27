"""ccfddl/ccf-deadlines: conference/{cat}/{name}.yml with per-year confs."""
from __future__ import annotations

import yaml

from agent.facts import Fact, normalize_tz, parse_date_range, parse_dt, split_place

SOURCE = "ccfddl"


def parse(text: str, slug: str, feed_url: str) -> list[Fact]:
    facts: list[Fact] = []
    docs = yaml.safe_load(text) or []
    for doc in docs:
        rank = ((doc.get("rank") or {}).get("core"))
        if rank:
            facts.append(Fact(slug=slug, kind="rank", source=SOURCE,
                              source_url=feed_url, data={"core": str(rank)}))
        for conf in doc.get("confs") or []:
            year = conf.get("year")
            if not year:
                continue
            link = conf.get("link") or feed_url
            tz = normalize_tz(conf.get("timezone"))
            for i, item in enumerate(conf.get("timeline") or [], start=1):
                cycle = {
                    "label": f"cycle {i}" if len(conf.get("timeline", [])) > 1 else "main",
                    "tz": tz,
                    "abstract_deadline": parse_dt(item.get("abstract_deadline")),
                    "submission_deadline": parse_dt(item.get("deadline")),
                }
                if item.get("comment"):
                    cycle["comment"] = str(item["comment"])
                if cycle["abstract_deadline"] or cycle["submission_deadline"]:
                    facts.append(Fact(slug=slug, kind="cycle", source=SOURCE,
                                      source_url=link, year=int(year), data=cycle))
            start, end = parse_date_range(conf.get("date") or "", int(year))
            city, country = split_place(conf.get("place"))
            if start or city:
                facts.append(Fact(slug=slug, kind="edition", source=SOURCE,
                                  source_url=link, year=int(year),
                                  data={"start_date": start, "end_date": end,
                                        "city": city, "country": country,
                                        "website": conf.get("link")}))
    return facts
