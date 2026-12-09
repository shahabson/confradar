"""sec-deadlines.github.io: one Jekyll data file for all venues.

Deadline lists may contain %Y/%y templates for deadlines that recur yearly
(e.g. PETS quarterly issues) — substituted relative to today.
"""
from __future__ import annotations

from datetime import date

import yaml

from agent.facts import Fact, parse_date_range, parse_dt, split_place, sub_year_patterns

SOURCE = "sec-deadlines"


def parse(text: str, wanted: dict[str, str], feed_url: str, today: date) -> list[Fact]:
    """wanted: {feed name -> our slug}."""
    facts: list[Fact] = []
    # The community file sometimes gains a stray TAB (YAML forbids tabs and
    # would reject the WHOLE file). A tab never carries meaning here.
    text = text.replace("\t", " ")
    for entry in yaml.safe_load(text) or []:
        slug = wanted.get(entry.get("name", ""))
        if slug is None:
            continue
        year = entry.get("year")
        link = entry.get("link") or feed_url
        tz = entry.get("timezone") or "AoE"
        deadlines = entry.get("deadline") or []
        for i, raw in enumerate(deadlines, start=1):
            raw = str(raw)
            # %Y/%y templates mark deadlines that recur every year — resolve
            # them relative to today; literal dates stay as written.
            d = parse_dt(sub_year_patterns(raw, today) if "%" in raw else raw)
            if d is None:
                continue
            facts.append(Fact(slug=slug, kind="cycle", source=SOURCE,
                              source_url=link, year=int(year) if year else None,
                              data={"label": f"cycle {i}" if len(deadlines) > 1 else "main",
                                    "submission_deadline": d, "tz": tz}))
        if year:
            start, end = parse_date_range(str(entry.get("date") or ""), int(year))
            city, country = split_place(entry.get("place"))
            if start or city:
                facts.append(Fact(slug=slug, kind="edition", source=SOURCE,
                                  source_url=link, year=int(year),
                                  data={"start_date": start, "end_date": end,
                                        "city": city, "country": country,
                                        "website": entry.get("link")}))
    return facts
