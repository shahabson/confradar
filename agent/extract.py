"""LLM extraction of official conference pages into structured facts.

The model is used as a narrow "messy page -> JSON" tool: a forced tool call
with a strict schema, `null` over guessing, and a verbatim evidence quote per
date. Everything it returns still passes agent/validate.py (which checks the
quotes actually appear in the page) and then the normal proposal review queue.
"""
from __future__ import annotations

from datetime import date

from app.config import settings

from agent.facts import CYCLE_FIELDS, Fact, parse_dt

SOURCE_PREFIX = "official"

TOOL = {
    "name": "report_extraction",
    "description": "Report every explicitly stated date found on the page.",
    "input_schema": {
        "type": "object",
        "properties": {
            "edition_year": {"type": ["integer", "null"],
                             "description": "Which edition/year the page is about"},
            "cycles": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "name": {"type": "string",
                                 "description": "e.g. 'Main track', 'Cycle 2', 'PoPETs Issue 3'"},
                        "section": {"type": "string",
                                    "description": "the exact heading of the table or section "
                                                   "these dates appear under on the page"},
                        **{f: {"type": ["string", "null"],
                               "description": "ISO date YYYY-MM-DD or null if not stated"}
                           for f in CYCLE_FIELDS},
                        "evidence": {
                            "type": "object",
                            "description": "For each non-null date field, a short VERBATIM quote "
                                           "from the page that states it",
                            "additionalProperties": {"type": "string"},
                        },
                    },
                    "required": ["name", "section", "evidence"],
                },
            },
            "event_start": {"type": ["string", "null"]},
            "event_end": {"type": ["string", "null"]},
            "city": {"type": ["string", "null"]},
            "country": {"type": ["string", "null"]},
            "notes": {"type": ["string", "null"],
                      "description": "ambiguities worth a human's attention"},
        },
        "required": ["cycles"],
    },
}

SYSTEM = """You extract conference dates from a call-for-papers or dates page.
Rules, in order of importance:
1. NEVER guess or infer a date. Only report dates the page states explicitly.
   A missing date is null. Reporting a wrong deadline is the worst failure.
2. For every date you report, copy a short verbatim quote (<=200 chars) from
   the page into `evidence` under that field name. No quote -> report null.
3. Dates in ISO YYYY-MM-DD. If the page gives only month+year, report null and
   mention it in notes.
4. One cycles[] entry per submission round (conferences may have several
   cycles, PoPETs has quarterly issues, ARR-fed venues have commitment
   deadlines). Abstract-registration deadlines go in abstract_deadline.
5. Deadlines are almost always 23:59 AoE; timezone differences go in notes.
6. Report ONLY the main paper track: the venue's primary call for full research
   papers, with each of its submission cycles or rounds (and journal-style
   issues such as PoPETs). Skip every other track even if its dates are on the
   page: short papers, workshops, tutorials, demos, posters, industry or
   showcase tracks, PhD or doctoral symposia, artifacts, resources, proposals,
   competitions. Pages often have one table per track: take each date from the
   main track's table only, and put that table's heading in `section`."""


def get_client():
    """Anthropic client, or None when no key is configured."""
    if not settings.anthropic_api_key:
        return None
    from anthropic import Anthropic

    return Anthropic(api_key=settings.anthropic_api_key)


def call_tool(client, model: str, system: str, prompt: str, tool: dict,
              max_tokens: int = 8000) -> dict:
    """One request answered through `tool`; returns the tool input.

    Current models (Claude Sonnet 5.5 and later) reject a forced tool_choice
    ("tool"/"any"), so the tool is offered with tool_choice "auto" and the
    prompt says to use it. Up-front thinking is kept at its lowest setting
    ("between_tools") and effort at medium: this is a reading job, and every
    answer still goes through the code's own quote checks."""
    resp = client.messages.create(
        model=model,
        max_tokens=max_tokens,
        system=system,
        messages=[{"role": "user", "content":
                   f"{prompt}\n\nAnswer only by calling the {tool['name']} tool."}],
        tools=[tool],
        tool_choice={"type": "auto"},
        thinking={"type": "between_tools"},
        output_config={"effort": "medium"},
    )
    for block in resp.content:
        if getattr(block, "type", None) == "tool_use":
            return dict(block.input)
    raise RuntimeError(f"model did not call {tool['name']} "
                       f"(stop_reason: {getattr(resp, 'stop_reason', '?')})")


def extract_page(client, acronym: str, year_hint: int | None, page_text: str) -> dict:
    """One tool call -> the raw extraction dict (unvalidated)."""
    hint = f" The page most likely concerns the {year_hint} edition." if year_hint else ""
    prompt = (
        f"Today is {date.today().isoformat()}. Venue: {acronym}.{hint}\n"
        f"Page text follows between the markers.\n<page>\n{page_text}\n</page>"
    )
    return call_tool(client, settings.extract_model, SYSTEM, prompt, TOOL)


def facts_from_extraction(result: dict, slug: str, year_hint: int | None, url: str) -> list[Fact]:
    """Validated extraction dict -> normalized facts for the diff engine."""
    source = f"{SOURCE_PREFIX}:{url.split('/')[2]}"
    year = result.get("edition_year") or year_hint
    facts: list[Fact] = []
    for cyc in result.get("cycles") or []:
        data = {"label": cyc.get("name") or "main", "tz": "AoE"}
        evidence = cyc.get("evidence") or {}
        quotes = {}
        for f in CYCLE_FIELDS:
            d = parse_dt(cyc.get(f))
            if d is not None:
                data[f] = d
                if evidence.get(f):
                    quotes[f] = evidence[f]
        if len(data) > 2:
            data["evidence"] = quotes
            facts.append(Fact(slug=slug, kind="cycle", source=source,
                              source_url=url, year=year, data=data))
    start, end = parse_dt(result.get("event_start")), parse_dt(result.get("event_end"))
    if year and (start or result.get("city")):
        facts.append(Fact(slug=slug, kind="edition", source=source, source_url=url,
                          year=year,
                          data={"start_date": start, "end_date": end or start,
                                "city": result.get("city"),
                                "country": result.get("country"), "website": url}))
    return facts
