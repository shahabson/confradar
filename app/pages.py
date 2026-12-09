"""Server-rendered pages: home table, conference detail, changelog, about."""
from __future__ import annotations

import hashlib
import html
import re
from datetime import date
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import RedirectResponse
from fastapi.templating import Jinja2Templates
from sqlalchemy import select
from sqlalchemy.orm import Session

from app import viz
from app.auth import is_admin
from app.config import settings
from app.db import get_session
from app.deadlines import MILESTONES, next_deadline
from app.models import ChangeLog, Conference
from app.queries import (
    acceptance_series,
    core_rank,
    latest_acceptance,
    load_conferences,
    next_event,
    primary_track,
    row_state,
)

router = APIRouter()
templates = Jinja2Templates(directory=str(Path(__file__).resolve().parent / "templates"))


def _asset_stamp() -> str:
    """Cache-buster for /static assets: a short content hash of the CSS/JS,
    appended as ?v=… so browsers can never keep serving a stale copy after
    an update. Recomputed on server (re)start."""
    static_dir = Path(__file__).resolve().parent / "static"
    h = hashlib.sha256()
    for p in sorted(static_dir.glob("*.css")) + sorted(static_dir.glob("*.js")):
        h.update(p.read_bytes())
    return h.hexdigest()[:8]


templates.env.globals["asset_v"] = _asset_stamp()


def _show_logout(request) -> bool:
    """Log-out button in the header: admin pages, logged in with a password."""
    path = request.url.path
    in_admin = (path.startswith("/admin") and path != "/admin/login") or path == "/changes"
    return in_admin and bool(settings.admin_password) and is_admin(request)


templates.env.globals["show_logout"] = _show_logout

MONTHS = ["", "Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]


def fmt_d(d: date | None) -> str:
    return f"{MONTHS[d.month]} {d.day}, {d.year}" if d else ""


def fmt_pmonth(d: date | None) -> str:
    """Proceedings dates are month-grain (publication month) — show 'Aug 2026'."""
    return f"{MONTHS[d.month]} {d.year}" if d else ""


def fmt_range(s: date | None, e: date | None) -> str:
    if not s:
        return ""
    if not e or e == s:
        return fmt_d(s)
    if s.year == e.year and s.month == e.month:
        return f"{MONTHS[s.month]} {s.day}–{e.day}, {s.year}"
    if s.year == e.year:
        return f"{MONTHS[s.month]} {s.day}–{MONTHS[e.month]} {e.day}, {s.year}"
    return f"{fmt_d(s)} – {fmt_d(e)}"


def fmt_rank_ed(s: str | None) -> str:
    """'ICORE (current portal, 2026); via myhuiban mirror' -> 'ICORE 2026'."""
    if not s:
        return ""
    base = "ICORE" if "ICORE" in s.upper() else "CORE"
    year = re.search(r"(19|20)\d{2}", s)
    return f"{base} {year.group(0)}" if year else base


def fmt_cycle_label(name: str | None, kind: str = "") -> str:
    """Compact cycle label for the deadline column; '' when it adds nothing."""
    if not name:
        return ""
    m = re.match(r"Commitment \(via (ARR [A-Za-z]+ \d{4})", name)
    if m:
        return f"via {m.group(1)}"
    base = name.split(" (")[0].strip()
    if base.lower() in (kind.lower(), "main track", "main cycle"):
        return ""
    return base


def safe_url(u) -> str:
    """Only http(s) URLs may become hrefs — stored data (feeds, LLM output,
    manual edits) must never smuggle javascript:/data: links into the site."""
    u = str(u or "").strip()
    return u if u.startswith(("http://", "https://")) else ""


templates.env.filters["d"] = fmt_d
templates.env.filters["pmonth"] = fmt_pmonth
templates.env.filters["drange"] = fmt_range
templates.env.filters["rank_ed"] = fmt_rank_ed
templates.env.filters["cycle_label"] = fmt_cycle_label
templates.env.filters["safe_url"] = safe_url


# --- home ------------------------------------------------------------------

def _home_rows(session: Session, today: date) -> list[dict]:
    rows = []
    for conf in load_conferences(session):
        nd = next_deadline(conf, today)
        state = None if nd else row_state(conf, today)
        ev = next_event(conf, today)
        rows.append(
            {
                "conf": conf,
                "core": core_rank(conf),
                "nd": nd,
                "days": (nd["date"] - today).days if nd else None,
                "state": state,
                "event": ev,
                "acc": latest_acceptance(conf),
                "search": f"{conf.acronym} {conf.name}".lower(),
            }
        )

    def sort_key(r):
        if r["nd"]:
            return (0, r["nd"]["date"])
        if r["state"] and r["state"]["date"]:
            return (1, r["state"]["date"])
        return (2, date.max)

    rows.sort(key=lambda r: (*sort_key(r), r["conf"].acronym))
    return rows


@router.get("/", include_in_schema=False)
def home(request: Request, session: Session = Depends(get_session)):
    today = date.today()
    rows = _home_rows(session, today)
    stamp = max(
        (c.last_verified for r in rows for c in r["conf"].cycles if c.last_verified),
        default=today,
    )
    return templates.TemplateResponse(
        request,
        "index.html",
        {"rows": rows, "today": today, "stamp": stamp, "active": "conferences"},
    )


# --- venue map -------------------------------------------------------------

@router.get("/map", include_in_schema=False)
def venue_map(request: Request, session: Session = Depends(get_session)):
    today = date.today()
    venues = viz.collect(load_conferences(session), today)
    return templates.TemplateResponse(
        request,
        "map.html",
        {
            "selectivity": viz.selectivity_svg(venues),
            "n": len(venues),
            "plotted": sum(1 for v in venues if v["rate"] is not None and v["subs"]),
            "today": today,
            "active": "map",
        },
    )


# --- detail ----------------------------------------------------------------

TIMELINE_LABELS = {
    "abstract_deadline": "Abstract",
    "submission_deadline": "Submission",
    "notification": "Notification",
    "camera_ready": "Camera-ready",
    "commitment_deadline": "Commitment",
}


def _current_cycle(conf: Conference, today: date):
    """The cycle owning the soonest future milestone; else the most recent cycle."""
    best = None
    for c in conf.cycles:
        for field, _ in MILESTONES:
            v = getattr(c, field)
            if v and v >= today and (best is None or v < best[0]):
                best = (v, c)
    if best:
        return best[1]
    dated = [
        (max(getattr(c, f) for f, _ in MILESTONES if getattr(c, f)), c)
        for c in conf.cycles
        if any(getattr(c, f) for f, _ in MILESTONES)
    ]
    return max(dated, key=lambda t: t[0])[1] if dated else None


def _timeline(conf: Conference, cycle, today: date) -> list[dict]:
    if cycle is None:
        return []
    steps = []
    for field, _ in MILESTONES:
        v = getattr(cycle, field)
        if v is None:
            continue
        label = TIMELINE_LABELS[field]
        if field == "submission_deadline" and cycle.cycle_type == "arr_commitment":
            label = "ARR submission"
        if field == "commitment_deadline":
            label = f"Commit to {conf.acronym}" if conf.kind == "conference" else "Commitment"
        steps.append({"label": label, "date": v, "past": v < today, "next": False})
    ed = cycle.edition or next_event(conf, today)
    if ed is not None and ed.start_date:
        steps.append({"label": "Conference", "date": ed.start_date, "past": ed.start_date < today,
                      "next": False, "sub": f"{fmt_range(ed.start_date, ed.end_date)}" + (f" · {ed.city}" if ed.city else "")})
    steps.sort(key=lambda s: s["date"])
    for s in steps:
        if not s["past"]:
            s["next"] = True
            break
    return steps


def _chart_svg(conf: Conference) -> str | None:
    """Small server-rendered SVG line chart of acceptance rate by year (single series)."""
    pts = acceptance_series(conf)
    if len(pts) < 2:
        return None
    w, h = 620, 214
    left, right, top, bottom = 46, 20, 16, 28
    years = [y for y, _ in pts]
    vals = [v for _, v in pts]
    lo = min(10.0, (min(vals) // 5) * 5)
    hi = max(30.0, -(-max(vals) // 5) * 5)
    x0, x1 = min(years), max(years)

    def x(yr):
        if x1 == x0:
            return left + (w - left - right) / 2
        return left + (yr - x0) * (w - left - right) / (x1 - x0)

    def y(v):
        return top + (hi - v) * (h - top - bottom) / (hi - lo)

    grid, labels = [], []
    step = 5
    v = lo
    while v <= hi:
        yy = y(v)
        major = v == lo
        grid.append(
            f'<line x1="{left}" y1="{yy:.1f}" x2="{w - right}" y2="{yy:.1f}" '
            f'stroke="var(--{"n500" if major else "n300"})" stroke-width="{1.5 if major else 1}"/>'
        )
        labels.append(
            f'<text x="{left - 8}" y="{yy + 3.5:.1f}" text-anchor="end" class="tick">'
            f'{int(v)}{"%" if v == hi else ""}</text>'
        )
        v += step
    for yr in years:
        labels.append(f'<text x="{x(yr):.1f}" y="{h - 8}" text-anchor="middle" class="tick">{yr}</text>')

    path = " ".join(f"{x(yr):.1f},{y(v):.1f}" for yr, v in pts)
    dots = []
    for i, (yr, v) in enumerate(pts):
        last = i == len(pts) - 1
        fill = "var(--accent)" if last else "var(--text)"
        dots.append(
            f'<g class="pt"><rect x="{x(yr) - 3:.1f}" y="{y(v) - 3:.1f}" width="6" height="6" fill="{fill}">'
            f"<title>{yr}: {v}%</title></rect></g>"
        )
    last_yr, last_v = pts[-1]
    end_label = (
        f'<text x="{x(last_yr) - 8:.1f}" y="{y(last_v) - 9:.1f}" text-anchor="end" class="endval">{last_v}%</text>'
    )
    return (
        f'<svg viewBox="0 0 {w} {h}" role="img" '
        f'aria-label="Acceptance rate of {html.escape(conf.acronym, quote=True)} by year">'
        + "".join(grid) + "".join(labels)
        + f'<polyline points="{path}" fill="none" stroke="var(--text)" stroke-width="2"/>'
        + "".join(dots) + end_label + "</svg>"
    )


@router.get("/conference/{slug}", include_in_schema=False)
def conference_page(slug: str, request: Request, session: Session = Depends(get_session)):
    conf = next((c for c in load_conferences(session) if c.slug == slug), None)
    if conf is None:
        raise HTTPException(status_code=404, detail=f"unknown conference: {slug}")
    today = date.today()
    cycle = _current_cycle(conf, today)
    ev = next_event(conf, today)
    tl_edition = cycle.edition if cycle is not None and cycle.edition is not None else ev
    tba_label = (
        ev.label
        if ev is not None and tl_edition is not None and ev.id != tl_edition.id
        else None
    )
    editions = [e for e in conf.editions]
    track = primary_track(conf)
    verified = max((c.last_verified for c in conf.cycles if c.last_verified), default=None)
    return templates.TemplateResponse(
        request,
        "conference.html",
        {
            "conf": conf,
            "core": core_rank(conf),
            "nd": next_deadline(conf, today),
            "cycle": cycle,
            "timeline": _timeline(conf, cycle, today),
            "event": ev,
            "tl_edition": tl_edition,
            "tba_label": tba_label,
            "editions": editions,
            "track": track,
            "chart": _chart_svg(conf),
            "today": today,
            "verified": verified,
            "active": "conferences",
        },
    )


# --- changelog + about -----------------------------------------------------

@router.get("/changes", include_in_schema=False)
def changes(request: Request, session: Session = Depends(get_session)):
    """Admin-only since 2026-08-27 (Ahmad's call): the audit changelog is part
    of the admin area, not the public site."""
    if not is_admin(request):
        return RedirectResponse("/admin/login", status_code=303)
    entries = list(
        session.scalars(select(ChangeLog).order_by(ChangeLog.applied_at.desc()).limit(200))
    )
    return templates.TemplateResponse(
        request, "changes.html", {"entries": entries, "active": "changes"}
    )


@router.get("/about", include_in_schema=False)
def about(request: Request):
    return templates.TemplateResponse(request, "about.html", {"active": "about"})
