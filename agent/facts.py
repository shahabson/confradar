"""Normalized facts extracted from feeds, plus date-parsing helpers."""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date

MONTHS = {
    m.lower(): i
    for i, m in enumerate(
        ["", "January", "February", "March", "April", "May", "June", "July",
         "August", "September", "October", "November", "December"], start=0)
    if m
}
for short, i in list(MONTHS.items()):
    MONTHS[short[:3]] = i

CYCLE_FIELDS = ("abstract_deadline", "submission_deadline", "notification",
                "camera_ready", "commitment_deadline")


@dataclass
class Fact:
    slug: str
    kind: str            # "cycle" | "edition" | "rank"
    source: str          # feed name, e.g. "ccfddl"
    source_url: str      # provenance link (official link from the feed if present)
    year: int | None = None
    data: dict = field(default_factory=dict)


def parse_dt(value) -> date | None:
    """'2026-08-25 23:59[:59]' or '2026-08-25' or date -> date."""
    if value is None:
        return None
    if isinstance(value, date):
        return value
    s = str(value).strip()
    m = re.match(r"(\d{4})-(\d{2})-(\d{2})", s)
    if not m:
        return None
    try:
        return date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
    except ValueError:
        return None


def parse_month_day(s: str, year: int) -> date | None:
    """'March 16' / 'Aug 3' -> date in the given year."""
    m = re.match(r"\s*([A-Za-z]+)\.?\s+(\d{1,2})", s or "")
    if not m or m.group(1).lower() not in MONTHS:
        return None
    try:
        return date(year, MONTHS[m.group(1).lower()], int(m.group(2)))
    except ValueError:
        return None


def parse_date_range(s: str, fallback_year: int | None = None) -> tuple[date | None, date | None]:
    """Human ranges from the feeds:
    'February 16 - 23, 2027' | 'July 27 - August 1, 2025' | 'May 17-20' (+year)
    | 'November 15-19, 2026' | 'May 22-27, 2022'
    """
    if not s or "tbd" in s.lower() or "tba" in s.lower():
        return None, None
    s = s.strip()
    ym = re.search(r"(\d{4})\s*$", s)
    year = int(ym.group(1)) if ym else fallback_year
    if year is None:
        return None, None
    body = re.sub(r",?\s*\d{4}\s*$", "", s)
    # 'Month D - Month D' or 'Month D - D'
    m = re.match(
        r"([A-Za-z]+)\.?\s+(\d{1,2})\s*[-–]\s*(?:([A-Za-z]+)\.?\s+)?(\d{1,2})\s*$", body
    )
    if m:
        m1 = MONTHS.get(m.group(1).lower())
        m2 = MONTHS.get(m.group(3).lower()) if m.group(3) else m1
        if m1 and m2:
            try:
                start = date(year, m1, int(m.group(2)))
                end_year = year + 1 if m2 < m1 else year
                end = date(end_year, m2, int(m.group(4)))
                return start, end
            except ValueError:
                return None, None
    single = parse_month_day(body, year)
    return (single, single) if single else (None, None)


def sub_year_patterns(s: str, today: date) -> str:
    """sec-deadlines templates recurring deadlines: %Y = current year, %y = next.
    After substitution, a date more than ~2 months past rolls into the next year.
    """
    out = s.replace("%Y", str(today.year)).replace("%y", str(today.year + 1))
    d = parse_dt(out)
    if d is not None and (today - d).days > 60:
        out = out.replace(str(d.year), str(d.year + 1), 1)
    return out


def normalize_tz(tz: str | None) -> str:
    if not tz:
        return "AoE"
    t = tz.strip()
    return "AoE" if t.upper() in ("AOE", "UTC-12", "UTC−12") else t


def split_place(place: str | None) -> tuple[str | None, str | None]:
    """'Montreal, Canada' -> ('Montreal', 'Canada'); single token -> (city, None)."""
    if not place:
        return None, None
    parts = [p.strip() for p in str(place).split(",") if p.strip()]
    if not parts:
        return None, None
    if len(parts) == 1:
        return parts[0], None
    return parts[0], parts[-1]
