"""ACL Rolling Review dates.md (GitHub mirror of aclrollingreview.org/dates).

Two markdown tables:
1. cycles:  | March 2026 | March 16 | ... | Meta-reviews | Cycle End |
2. venues:  | [EMNLP 2026](url) | May 25, 2026 | August 2, 2026 |
"""
from __future__ import annotations

import re
from datetime import date

from agent.facts import MONTHS, Fact, parse_month_day, parse_dt

SOURCE = "arr-dates"
ARR_URL = "https://aclrollingreview.org/dates"


def _clean_cell(cell: str) -> str:
    cell = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", cell)  # strip markdown links
    return cell.strip().rstrip("*").strip()


def _rows(text: str) -> list[list[str]]:
    rows = []
    for line in text.splitlines():
        line = line.strip()
        if line.startswith("|") and not re.match(r"^\|[\s:|-]+\|$", line):
            cells = [_clean_cell(c) for c in line.strip("|").split("|")]
            rows.append(cells)
    return rows


def _full_date(s: str) -> date | None:
    """'May 25, 2026' -> date; 'January, 2027' (no day) -> None."""
    m = re.match(r"([A-Za-z]+)\.?\s+(\d{1,2}),\s*(\d{4})", s or "")
    if not m or m.group(1).lower() not in MONTHS:
        return None
    try:
        return date(int(m.group(3)), MONTHS[m.group(1).lower()], int(m.group(2)))
    except ValueError:
        return None


def parse(text: str, venue_slugs: dict[str, str]) -> list[Fact]:
    facts: list[Fact] = []
    arr_by_submission: dict[date, Fact] = {}
    rows = _rows(text)

    for cells in rows:
        head = cells[0]
        # --- cycle table rows: 'March 2026' | 'March 16' | ... (7 columns) ---
        m = re.match(r"^([A-Za-z]+)\s+(\d{4})$", head)
        if m and len(cells) >= 6 and m.group(1).lower() in MONTHS:
            year = int(m.group(2))
            submission = parse_month_day(cells[1], year)
            meta = parse_month_day(cells[-2], year)
            if submission:
                fact = Fact(slug="arr", kind="cycle", source=SOURCE,
                            source_url=ARR_URL, year=year,
                            data={"label": f"{head} cycle",
                                  "submission_deadline": submission,
                                  "notification": meta,
                                  "tz": "AoE"})
                facts.append(fact)
                arr_by_submission[submission] = fact
            continue

        # --- venue table rows: 'EMNLP 2026' | final ARR date | commitment ---
        if len(cells) == 3:
            submission = _full_date(cells[1])
            commitment = _full_date(cells[2])
            if submission is None and commitment is None:
                continue
            # the venue's commitment date is also the commitment milestone of
            # the ARR cycle whose submission date it names
            if submission and commitment and submission in arr_by_submission:
                arr_by_submission[submission].data.setdefault(
                    "commitment_deadline", commitment
                )
            for name_match in re.finditer(r"([A-Za-z]+)\s+(\d{4})", head):
                slug = venue_slugs.get(name_match.group(1))
                if slug is None:
                    continue
                facts.append(Fact(slug=slug, kind="cycle", source=SOURCE,
                                  source_url=ARR_URL, year=int(name_match.group(2)),
                                  data={"label": "commitment via ARR",
                                        "submission_deadline": submission,
                                        "commitment_deadline": commitment,
                                        "tz": "AoE"}))
    return facts
