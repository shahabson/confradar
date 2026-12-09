"""Hard gates on LLM extraction results, applied BEFORE facts are built.

A field survives only if: its evidence quote actually appears in the page
text, the date parses, the year is plausible, and the cycle's dates are in a
sane order. Everything dropped is reported, never silently discarded.
"""
from __future__ import annotations

import re
from datetime import date

from agent.facts import CYCLE_FIELDS, parse_dt

YEAR_WINDOW = (-1, 3)  # accepted range relative to today.year

# ordering constraints: (earlier, later, strict)
ORDER = [
    ("abstract_deadline", "submission_deadline", False),
    ("submission_deadline", "notification", True),
    ("notification", "camera_ready", False),
    ("submission_deadline", "commitment_deadline", True),
]


def _norm(s: str) -> str:
    return re.sub(r"\s+", " ", s).strip().lower()


def _quote_in_page(quote: str, page_text: str) -> bool:
    q = _norm(quote)
    if len(q) < 8:
        return False
    return q in _norm(page_text)


# Cycles from a side track are dropped even if the model reported them.
# "Research & Industry Track Papers" stays: a main-track word wins.
MINOR_TRACK = re.compile(
    r"\b(short|workshops?|tutorials?|demos?|demonstrations?|posters?|industry|"
    r"showcase|forum|phd|doctoral|student|artifacts?|resources?|proposals?|"
    r"competitions?|challenges?|web4all|position)\b", re.I)
MAIN_TRACK = re.compile(r"\b(research|main|technical)\b", re.I)


def is_minor_track(*labels: str | None) -> bool:
    text = " ".join(x for x in labels if x)
    return bool(MINOR_TRACK.search(text)) and not MAIN_TRACK.search(text)


def validate_extraction(result: dict, page_text: str, today: date,
                        context: str) -> tuple[dict, list[str]]:
    """Returns (cleaned result, issues). Fields that fail a gate are nulled."""
    issues: list[str] = []
    cleaned = dict(result)
    cleaned_cycles = []

    for cyc in result.get("cycles") or []:
        if is_minor_track(cyc.get("name"), cyc.get("section")):
            issues.append(f"{context} · {cyc.get('name', '?')}: not the main paper track "
                          f"({cyc.get('section') or 'no section'}) — dropped")
            continue
        out = dict(cyc)
        evidence = dict(cyc.get("evidence") or {})
        for f in CYCLE_FIELDS:
            raw = out.get(f)
            if raw is None:
                continue
            d = parse_dt(raw)
            where = f"{context} · {cyc.get('name', '?')} · {f}"
            if d is None:
                issues.append(f"{where}: unparseable date {raw!r} — dropped")
                out[f] = None
                continue
            if not (today.year + YEAR_WINDOW[0] <= d.year <= today.year + YEAR_WINDOW[1]):
                issues.append(f"{where}: implausible year {d.year} — dropped")
                out[f] = None
                continue
            quote = evidence.get(f)
            if not quote or not _quote_in_page(quote, page_text):
                issues.append(f"{where}: evidence quote not found in page — dropped")
                out[f] = None
                evidence.pop(f, None)
        # ordering gates: on violation drop the LATER field (keep the anchor)
        for earlier, later, strict in ORDER:
            d1, d2 = parse_dt(out.get(earlier)), parse_dt(out.get(later))
            if d1 and d2 and (d2 < d1 or (strict and d2 == d1)):
                issues.append(
                    f"{context} · {cyc.get('name', '?')}: {later} {d2} not after "
                    f"{earlier} {d1} — dropped {later}"
                )
                out[later] = None
                evidence.pop(later, None)
        out["evidence"] = evidence
        if any(out.get(f) for f in CYCLE_FIELDS):
            cleaned_cycles.append(out)

    cleaned["cycles"] = cleaned_cycles

    for f in ("event_start", "event_end"):
        raw = cleaned.get(f)
        if raw is not None and parse_dt(raw) is None:
            issues.append(f"{context}: unparseable {f} {raw!r} — dropped")
            cleaned[f] = None
    s, e = parse_dt(cleaned.get("event_start")), parse_dt(cleaned.get("event_end"))
    if s and e and e < s:
        issues.append(f"{context}: event_end before event_start — dropped both")
        cleaned["event_start"] = cleaned["event_end"] = None
    return cleaned, issues
