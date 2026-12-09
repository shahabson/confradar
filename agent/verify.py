"""A second check on every proposal before it reaches the review queue.

Three layers, cheapest first:

1. Noise rules (plain code). Drop proposals that are wrong in kind (a feed's
   "direct" cycle for a venue that only takes submissions via ARR) and flag
   ones a human must look at (a "city" that is a venue building, feeds that
   disagree with each other).
2. Official-page check (Claude). One call per venue reads the venue's own
   page(s) and judges each claim: confirmed / contradicted / not_found, with
   verbatim quotes. The code then checks that every quote really is on the
   page AND really contains the claimed value, so the model cannot confirm
   anything by assertion alone.
3. Policy. A brand-new fact (empty -> value) that passed the check goes live
   on its own (CONFRADAR_AUTO_APPLY_NEW, default on). A change to an existing
   value still waits for a human, pre-checked, unless
   CONFRADAR_AUTO_APPLY_CHANGES is turned on.
"""
from __future__ import annotations

import json
import re
import unicodedata
from dataclasses import dataclass, field
from datetime import date

from agent.diff import Draft
from agent.facts import CYCLE_FIELDS, MONTHS
from agent.validate import _quote_in_page

FEED_SOURCES = {"ai-deadlines", "ccfddl", "sec-deadlines"}
# Machine-readable data published by the venue's own organisation: as good as
# the official page. (ACL Anthology metadata; ARR's own dates file.)
TRUSTED_SOURCES = ("official:aclanthology", "arr-dates")
DATE_FIELDS = set(CYCLE_FIELDS) | {"start_date", "end_date", "proceedings_published_on"}
VENUE_WORDS = re.compile(
    r"(centro|center|centre|convention|congress|exhibition|expo\b|hall\b|hotel|"
    r"palace|palais|messe|arena|resort|campus|universit)", re.I)
MAX_PAGE_CHARS = 24_000

CONFIRMED, CONTRADICTED, NOT_FOUND, NO_PAGE, TRUSTED = (
    "confirmed", "contradicted", "not_found", "no_page", "trusted")


@dataclass
class Verdict:
    status: str                      # one of the constants above
    quotes: list[str] = field(default_factory=list)
    note: str | None = None


# --- 1. noise rules -----------------------------------------------------------

def _payload(d: Draft) -> dict:
    try:
        return json.loads(d.new_value) if d.field.startswith("new_") else {}
    except (TypeError, ValueError):
        return {}


def _merge_new_cycles(drafts: list[Draft]) -> list[Draft]:
    """Two feeds announcing the same new cycle (same venue, edition and
    deadline) must become ONE proposal, or approving both creates the cycle
    twice. The fuller payload wins; a clash on any shared date is flagged."""
    out: list[Draft] = []
    seen: dict[tuple, Draft] = {}
    for d in drafts:
        if d.field != "new_cycle":
            out.append(d)
            continue
        p = _payload(d)
        anchor = p.get("submission_deadline") or p.get("commitment_deadline")
        key = (d.entity_ref, p.get("edition_id"), anchor)
        if anchor is None or key not in seen:
            seen[key] = d
            out.append(d)
            continue
        kept = seen[key]
        kp = _payload(kept)
        clash = [f for f in CYCLE_FIELDS if p.get(f) and kp.get(f) and p[f] != kp[f]]
        if len([f for f in CYCLE_FIELDS if p.get(f)]) > len([f for f in CYCLE_FIELDS if kp.get(f)]):
            kept.new_value = d.new_value
        for s_, u in zip(d.sources, d.source_urls):
            if s_ not in kept.sources:
                kept.sources.append(s_)
                kept.source_urls.append(u)
        if clash:
            kept.flags.append("the sources disagree on " + ", ".join(clash))
    return out


def apply_rules(drafts: list[Draft], conferences: dict,
                dropped: list[Draft] | None = None) -> tuple[list[Draft], list[str]]:
    """Returns (kept drafts, notes about what was dropped). Dropped drafts are
    also appended to `dropped`, so older pending copies can be retired."""
    notes: list[str] = []
    survivors = []
    for d in drafts:
        conf = conferences.get(d.slug)
        if (conf is not None and conf.uses_arr and d.field == "new_cycle"
                and set(d.sources) <= FEED_SOURCES):
            notes.append(f"dropped {d.context}: {conf.acronym} takes submissions only "
                         "through ARR, so a feed's 'direct' cycle is the ARR date mislabelled")
            if dropped is not None:
                dropped.append(d)
            continue
        survivors.append(d)
    drafts = _merge_new_cycles(survivors)

    values: dict[tuple, set] = {}
    for d in drafts:
        values.setdefault((d.entity_ref, d.field), set()).add(d.new_value)
    kept = []
    for d in drafts:
        city = d.new_value if d.field == "city" else _payload(d).get("city")
        if city and VENUE_WORDS.search(str(city)):
            d.flags.append(f"“{city}” looks like a venue building, not a city")
        if not d.field.startswith("new_") and len(values[(d.entity_ref, d.field)]) > 1:
            d.flags.append("the sources disagree on this value")
        kept.append(d)
    return kept, notes


def already_done(session, p) -> bool:
    """Is what this pending proposal asks for already in the database?
    (Applied another way: by a later proposal, a merged cycle, a manual edit.)"""
    from app.models import AcceptanceStat, CfpCycle, Conference, Edition

    kind, _, ident = (p.entity_ref or "").partition(":")
    try:
        payload = json.loads(p.new_value) if p.field.startswith("new_") else {}
        if kind == "edition" and p.field == "new_stat":
            ed = session.get(Edition, int(ident))
            return ed is not None and any(s.track == payload.get("track")
                                          for s in ed.acceptance_stats)
        if kind in ("cycle", "edition", "stat"):
            model = {"cycle": CfpCycle, "edition": Edition, "stat": AcceptanceStat}[kind]
            obj = session.get(model, int(ident))
            if obj is None or not hasattr(obj, p.field):
                return False
            cur = getattr(obj, p.field)
            if cur is None:
                return False
            cur = cur.isoformat() if isinstance(cur, date) else str(cur)
            return cur.rstrip("/") == str(p.new_value).rstrip("/")
        if kind == "conference":
            conf = session.get(Conference, int(ident))
            if conf is None:
                return False
            if p.field == "new_cycle":
                return any(
                    c.edition_id == payload.get("edition_id")
                    and getattr(c, f) is not None
                    and getattr(c, f).isoformat() == payload.get(f)
                    for c in conf.cycles
                    for f in ("submission_deadline", "commitment_deadline"))
            if p.field == "new_edition":
                return any(e.year == payload.get("year") for e in conf.editions)
    except (ValueError, TypeError, KeyError):
        return False
    return False


# --- 2. what a proposal claims, and whether a quote supports it ---------------

def claim_values(d: Draft) -> list[tuple[str, str]]:
    """(label, value) pairs a quote must show to confirm this draft.
    Empty list = nothing checkable on a page (links, ranks)."""
    if d.field in DATE_FIELDS or d.field in ("city", "accepted"):
        return [(d.field, d.new_value)]
    p = _payload(d)
    if d.field == "new_cycle":
        return [(f, p[f]) for f in CYCLE_FIELDS if p.get(f)]
    if d.field == "new_edition":
        return [(f, str(p[f])) for f in ("start_date", "end_date", "city") if p.get(f)]
    if d.field == "new_stat" and p.get("accepted"):
        return [("accepted", str(p["accepted"]))]
    return []


def _fold(s: str) -> str:
    s = unicodedata.normalize("NFKD", s)
    s = "".join(c for c in s if not unicodedata.combining(c))
    return re.sub(r"\s+", " ", s).casefold()


def _date_in(iso: str, quote: str) -> bool:
    try:
        d = date.fromisoformat(iso)
    except ValueError:
        return False
    q = _fold(quote)
    if iso in q:
        return True
    day = rf"(?<!\d)0?{d.day}(?:st|nd|rd|th)?(?!\d)"
    if not re.search(day, q):
        return False
    names = [n for n, m in MONTHS.items() if m == d.month]
    if any(re.search(rf"\b{n}\b", q) for n in names):
        return True
    # numeric day.month forms, e.g. 04.01.2027 or 4/1
    return bool(re.search(rf"(?<!\d)0?{d.day}[./]0?{d.month}(?!\d)", q))


def _number_in(value: str, quote: str) -> bool:
    q = re.sub("(?<=\\d)[,.\u202f\u00a0 ](?=\\d{3}(?!\\d))", "", quote)
    return bool(re.search(rf"(?<!\d){re.escape(value)}(?!\d)", q))


def value_in(label: str, value: str, quote: str) -> bool:
    if label in DATE_FIELDS:
        return _date_in(value, quote)
    if label == "accepted":
        return _number_in(value, quote)
    return _fold(value) in _fold(quote)


def check_quotes(values: list[tuple[str, str]], quotes: list[str], page: str) -> bool:
    """Every quote is really on the page, and every value appears in one of them."""
    real = [q for q in quotes if q and _quote_in_page(q, page)]
    if not real or len(real) < len([q for q in quotes if q]):
        return False
    return all(any(value_in(lbl, val, q) for q in real) for lbl, val in values)


# --- 2b. the official-page check (Claude) --------------------------------------

TOOL = {
    "name": "report_verdicts",
    "description": "Report a verdict for every numbered claim.",
    "input_schema": {
        "type": "object",
        "properties": {
            "verdicts": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "id": {"type": "integer"},
                        "verdict": {"type": "string",
                                    "enum": [CONFIRMED, CONTRADICTED, NOT_FOUND]},
                        "quotes": {"type": "array", "items": {"type": "string"},
                                   "description": "short VERBATIM quotes from the page"},
                        "note": {"type": ["string", "null"]},
                    },
                    "required": ["id", "verdict", "quotes"],
                },
            },
        },
        "required": ["verdicts"],
    },
}

SYSTEM = """You check proposed updates for a conference-deadline website against
the venue's own official page(s). For each numbered claim, answer:
- confirmed: the page explicitly states exactly this value for exactly this
  thing (same edition year, same cycle or track, same kind of date).
- contradicted: the page explicitly states a different value for this thing.
- not_found: the page does not say it, or only vaguely (month only, "TBA").
Rules:
1. Never infer or calculate. A date for another edition, a workshop, or another
   kind of deadline does not confirm anything.
2. For confirmed or contradicted, copy short VERBATIM quotes (<=200 characters
   each) from the page. For confirmed, every value in the claim must appear in
   your quotes. If you cannot quote it, answer not_found.
3. When unsure, answer not_found. A wrong "confirmed" is the worst mistake."""


def _describe(i: int, d: Draft) -> str:
    vals = ", ".join(f"{lbl} = {val}" for lbl, val in claim_values(d))
    old = f" (currently {d.old_value})" if d.old_value and not d.field.startswith("new_") else ""
    return f"[{i}] {d.context} — {d.field}{old}: {vals}"


def ask_model(client, model: str, acronym: str, claims: list[tuple[int, Draft]],
              pages: list[tuple[str, str]]) -> dict[int, dict]:
    body = "\n".join(_describe(i, d) for i, d in claims)
    page_txt = "\n".join(f'<page url="{u}">\n{t[:MAX_PAGE_CHARS]}\n</page>' for u, t in pages)
    prompt = (f"Today is {date.today().isoformat()}. Venue: {acronym}.\n"
              f"Claims to check:\n{body}\n\nOfficial page text:\n{page_txt}")
    from agent.extract import call_tool

    out = call_tool(client, model, SYSTEM, prompt, TOOL)
    return {int(v["id"]): v for v in out.get("verdicts", [])
            if isinstance(v, dict) and "id" in v}


def precheck(d: Draft, pages: list[tuple[str, str]]) -> Verdict | None:
    """Verdicts that need no model call."""
    if any(s in TRUSTED_SOURCES for s in d.sources):
        return Verdict(TRUSTED)
    if d.evidence and pages and any(s.startswith("official") for s in d.sources):
        page = "\n".join(t for _, t in pages)
        if check_quotes(claim_values(d), [d.evidence], page):
            return Verdict(CONFIRMED, [d.evidence])
    if not claim_values(d):
        return Verdict(NOT_FOUND, note="nothing on a page to check for this kind of value")
    if not pages:
        return Verdict(NO_PAGE)
    return None


def verify_drafts(client, model: str, drafts: list[Draft], conferences: dict,
                  pages_by_slug: dict[str, list[tuple[str, str]]],
                  errors: list[str]) -> dict[int, Verdict]:
    """Verdict per draft index. Without a client only prechecks run."""
    out: dict[int, Verdict] = {}
    todo: dict[str, list[tuple[int, Draft]]] = {}
    for i, d in enumerate(drafts):
        pages = pages_by_slug.get(d.slug or "", [])
        v = precheck(d, pages)
        if v is not None:
            out[i] = v
        elif client is None:
            out[i] = Verdict(NOT_FOUND, note="not checked (no API key)")
        else:
            todo.setdefault(d.slug, []).append((i, d))

    for slug, claims in todo.items():
        pages = pages_by_slug[slug]
        page = "\n".join(t for _, t in pages)
        conf = conferences.get(slug)
        try:
            answers = ask_model(client, model, conf.acronym if conf else slug, claims, pages)
        except Exception as exc:  # noqa: BLE001 - one venue failing must not stop the run
            errors.append(f"verify/{slug}: {exc}")
            for i, _ in claims:
                out[i] = Verdict(NOT_FOUND, note="check failed (see errors)")
            continue
        for i, d in claims:
            a = answers.get(i) or {}
            quotes = [q for q in (a.get("quotes") or []) if isinstance(q, str)]
            status = a.get("verdict")
            if status == CONFIRMED and not check_quotes(claim_values(d), quotes, page):
                out[i] = Verdict(NOT_FOUND, quotes,
                                 "model said confirmed, but its quotes did not show the value")
            elif status == CONTRADICTED and not any(_quote_in_page(q, page) for q in quotes):
                out[i] = Verdict(NOT_FOUND, note="model said contradicted without a real quote")
            elif status in (CONFIRMED, CONTRADICTED):
                out[i] = Verdict(status, quotes, a.get("note"))
            else:
                out[i] = Verdict(NOT_FOUND, note=a.get("note"))
    return out


# --- 3. policy -----------------------------------------------------------------

def decide(d: Draft, v: Verdict, auto_new: bool, auto_changes: bool) -> str:
    """'auto' (apply without a click) or 'review'."""
    if d.flags or v.status not in (CONFIRMED, TRUSTED):
        return "review"
    is_new = d.old_value is None
    return "auto" if (auto_new if is_new else auto_changes) else "review"


def adjusted_confidence(base: float, v: Verdict) -> float:
    if v.status in (CONFIRMED, TRUSTED):
        return 0.95
    if v.status == CONTRADICTED:
        return 0.2
    return base


def annotation(d: Draft, v: Verdict) -> str:
    """One line for the review queue, leading with the verdict."""
    q = f" “{v.quotes[0][:200]}”" if v.quotes else ""
    head = {
        CONFIRMED: f"✓ Confirmed on official page:{q}",
        TRUSTED: f"✓ Official data ({', '.join(d.sources)})",
        CONTRADICTED: f"✗ Official page disagrees:{q}",
        NO_PAGE: "? No official page to check against",
    }.get(v.status, "? Not found on official page")
    parts = [head]
    if v.note:
        parts.append(v.note)
    parts += [f"⚠ {f}" for f in d.flags]
    parts.append(f"{d.context} · sources: {', '.join(d.sources)}")
    return " · ".join(parts)
