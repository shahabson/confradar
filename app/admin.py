"""Admin: proposal review queue, agent run history, manual editing.

Auth model (single user): if CONFRADAR_ADMIN_PASSWORD is unset, the admin is
open — fine for localhost development. When set (production), a login form
issues a signed session cookie derived from the password.

Manual edits are first-class data changes: every changed field is written to
the ChangeLog (applied_by "ahmad"), and edited cycles get last_verified
stamped — same guarantees as agent-proposed changes.
"""
from __future__ import annotations

import logging
import time
from collections import deque
from datetime import date
from pathlib import Path
from urllib.parse import quote, urlparse

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import RedirectResponse
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.auth import (
    COOKIE,
    SESSION_S,
    end_session,
    is_admin as _authed,
    new_session,
    password_ok,
)
from app.config import settings
from app.db import get_session
from app.models import (
    AcceptanceStat,
    AgentRun,
    CfpCycle,
    ChangeLog,
    Conference,
    Edition,
    Proposal,
)
from app.pages import safe_url, templates
from app.queries import load_conferences

router = APIRouter(prefix="/admin")
log = logging.getLogger("confradar.security")
URL_FIELDS = {"cfp_url", "source_url", "website_url", "proceedings_url"}

CYCLE_FIELDS_EDIT = [
    ("name", "text"), ("cycle_type", "text"), ("status", "text"),
    ("abstract_deadline", "date"), ("submission_deadline", "date"),
    ("notification", "date"), ("camera_ready", "date"),
    ("commitment_deadline", "date"), ("tz_label", "text"),
    ("cfp_url", "text"), ("source_url", "text"),
]
EDITION_FIELDS_EDIT = [
    ("city", "text"), ("country", "text"), ("status", "text"),
    ("start_date", "date"), ("end_date", "date"), ("website_url", "text"),
    ("proceedings_venue", "text"), ("proceedings_url", "text"),
    ("proceedings_published_on", "date"),
]


# --- request-forgery protection for state-changing routes -------------------
# 1) The Host header must be one we serve (blocks DNS-rebinding tricks).
# 2) If the browser sent an Origin/Referer, it must match that host (blocks
#    cross-site POSTs — including drive-by requests to localhost from a
#    malicious page open in the same browser).

def _allowed_hosts() -> set[str]:
    hosts = {"localhost", "127.0.0.1", "[::1]", "testserver"}
    if settings.domain:
        hosts.add(settings.domain.lower())
    return hosts


def guard_admin_post(request: Request) -> None:
    host = (request.headers.get("host") or "").split(":")[0].lower()
    if host not in _allowed_hosts():
        raise HTTPException(status_code=403, detail="unexpected Host header")
    source = request.headers.get("origin") or request.headers.get("referer")
    if source:
        src_host = (urlparse(source).netloc or "").split(":")[0].lower()
        if src_host != host:
            raise HTTPException(status_code=403, detail="cross-origin request rejected")


# --- login rate limiting (in-memory; single-process deployment) -------------
# Per IP: 5 failures a minute. Across all IPs: 100 failures an hour, which caps
# a spread-out guessing attack. (A flood of failures can lock the login for up
# to an hour; restarting the web container clears it.) The client IP is the
# real one because Caddy overwrites X-Forwarded-For and port 8000 is not
# published, so only Caddy can reach uvicorn.
_attempts: dict[str, deque] = {}
_global: deque = deque()
MAX_ATTEMPTS, WINDOW_S = 5, 60.0
GLOBAL_MAX, GLOBAL_WINDOW_S = 100, 3600.0


def _prune_attempts(now: float) -> None:
    for ip in list(_attempts):
        q = _attempts[ip]
        while q and now - q[0] > WINDOW_S:
            q.popleft()
        if not q:
            del _attempts[ip]
    while _global and now - _global[0] > GLOBAL_WINDOW_S:
        _global.popleft()


def _rate_limited(ip: str) -> bool:
    now = time.monotonic()
    _prune_attempts(now)
    return len(_attempts.get(ip, ())) >= MAX_ATTEMPTS or len(_global) >= GLOBAL_MAX


def _record_attempt(ip: str) -> None:
    now = time.monotonic()
    _attempts.setdefault(ip, deque()).append(now)
    _global.append(now)


def reset_rate_limits() -> None:
    _attempts.clear()
    _global.clear()


def _context(session: Session, p: Proposal) -> str:
    """Human label for the entity a proposal touches."""
    kind, _, ident = p.entity_ref.partition(":")
    try:
        if kind == "cycle":
            c = session.get(CfpCycle, int(ident))
            if c:
                where = c.edition.label if c.edition else c.conference.acronym
                return f"{where} · {c.name}"
        elif kind == "edition":
            e = session.get(Edition, int(ident))
            if e:
                return f"{e.conference.acronym} · {e.label}"
        elif kind == "stat":
            s = session.get(AcceptanceStat, int(ident))
            if s:
                return f"{s.edition.conference.acronym} · {s.edition.label} · {s.track}"
        elif kind == "conference":
            c = session.get(Conference, int(ident))
            if c:
                return c.acronym
    except (ValueError, AttributeError):
        pass
    return p.entity_ref


@router.get("", include_in_schema=False)
def queue(request: Request, session: Session = Depends(get_session)):
    if not _authed(request):
        return RedirectResponse("/admin/login", status_code=303)
    pending = list(session.scalars(
        select(Proposal).where(Proposal.status == "pending").order_by(Proposal.id)
    ))
    decided = list(session.scalars(
        select(Proposal).where(Proposal.status != "pending")
        .order_by(Proposal.decided_at.desc()).limit(15)
    ))
    runs = list(session.scalars(
        select(AgentRun).order_by(AgentRun.id.desc()).limit(10)
    ))
    rows = [{"p": p, "context": _context(session, p)} for p in pending]
    return templates.TemplateResponse(
        request, "admin.html",
        {"rows": rows, "decided": decided, "runs": runs, "active": "admin",
         "auth_off": not settings.admin_password},
    )


@router.post("/proposals/{pid}/{action}", include_in_schema=False)
def decide(pid: int, action: str, request: Request,
           session: Session = Depends(get_session)):
    guard_admin_post(request)
    if not _authed(request):
        return RedirectResponse("/admin/login", status_code=303)
    from agent.apply import approve, reject  # imported here to keep app importable without agent

    p = session.get(Proposal, pid)
    if p is not None and p.status == "pending":
        try:
            if action == "approve":
                approve(session, p)
            elif action == "reject":
                reject(session, p)
        except ValueError as exc:  # e.g. target row gone, value not a valid URL
            session.rollback()
            log.warning("proposal %s not applied: %s", pid, exc)
    return RedirectResponse("/admin", status_code=303)


# --- manual editing --------------------------------------------------------

def _parse(value: str, kind: str, field: str, problems: list[str]):
    value = (value or "").strip()
    if value == "":
        return None
    if kind == "date":
        try:
            return date.fromisoformat(value)
        except ValueError:
            problems.append(f"{field}: not a date (use YYYY-MM-DD): {value!r}")
            return "__INVALID__"
    if field in URL_FIELDS and not safe_url(value):
        problems.append(f"{field}: must start with http:// or https://")
        return "__INVALID__"
    return value


def _apply_edits(session: Session, obj, spec, form, entity_ref: str,
                 problems: list[str]) -> int:
    changed = 0
    for field, kind in spec:
        if field not in form:
            continue
        new = _parse(form[field], kind, field, problems)
        if new == "__INVALID__":
            continue
        old = getattr(obj, field)
        if old == new or (old is None and new is None):
            continue
        # never blank a required text column
        if new is None and field in ("name", "status", "cycle_type", "tz_label"):
            continue
        setattr(obj, field, new)
        session.add(ChangeLog(
            entity_ref=entity_ref, field=field,
            old_value=str(old) if old is not None else None,
            new_value=str(new) if new is not None else None,
            source_url=safe_url(form.get("edit_source")) or None,
            applied_by="ahmad",
        ))
        changed += 1
    return changed


def _back(slug: str, msg: str) -> RedirectResponse:
    return RedirectResponse(f"/admin/edit/{slug}?msg={quote(msg)}", status_code=303)


@router.get("/edit", include_in_schema=False)
def edit_index(request: Request, session: Session = Depends(get_session)):
    if not _authed(request):
        return RedirectResponse("/admin/login", status_code=303)
    confs = load_conferences(session)
    return templates.TemplateResponse(
        request, "admin_edit_index.html", {"confs": confs, "active": "admin", "auth_off": not settings.admin_password}
    )


@router.get("/edit/{slug}", include_in_schema=False)
def edit_venue(slug: str, request: Request, msg: str | None = None,
               session: Session = Depends(get_session)):
    if not _authed(request):
        return RedirectResponse("/admin/login", status_code=303)
    conf = next((c for c in load_conferences(session) if c.slug == slug), None)
    if conf is None:
        return RedirectResponse("/admin/edit", status_code=303)
    return templates.TemplateResponse(
        request, "admin_edit.html",
        {"conf": conf, "msg": msg, "cycle_fields": CYCLE_FIELDS_EDIT,
         "edition_fields": EDITION_FIELDS_EDIT, "active": "admin"},
    )


@router.post("/edit/cycle/{cid}", include_in_schema=False)
async def edit_cycle(cid: int, request: Request, session: Session = Depends(get_session)):
    guard_admin_post(request)
    if not _authed(request):
        return RedirectResponse("/admin/login", status_code=303)
    cycle = session.get(CfpCycle, cid)
    if cycle is None:
        return RedirectResponse("/admin/edit", status_code=303)
    slug = cycle.conference.slug
    form = dict(await request.form())
    problems: list[str] = []
    changed = _apply_edits(session, cycle, CYCLE_FIELDS_EDIT, form,
                           f"cycle:{cid}", problems)
    if changed:
        cycle.last_verified = date.today()
    session.commit()
    msg = f"saved {changed} change(s) to “{cycle.name}”"
    if problems:
        msg += " · " + " · ".join(problems)
    return _back(slug, msg)


@router.post("/edit/edition/{eid}", include_in_schema=False)
async def edit_edition(eid: int, request: Request, session: Session = Depends(get_session)):
    guard_admin_post(request)
    if not _authed(request):
        return RedirectResponse("/admin/login", status_code=303)
    edition = session.get(Edition, eid)
    if edition is None:
        return RedirectResponse("/admin/edit", status_code=303)
    slug = edition.conference.slug
    form = dict(await request.form())
    problems: list[str] = []
    changed = _apply_edits(session, edition, EDITION_FIELDS_EDIT, form,
                           f"edition:{eid}", problems)
    session.commit()
    msg = f"saved {changed} change(s) to {edition.label}"
    if problems:
        msg += " · " + " · ".join(problems)
    return _back(slug, msg)


@router.post("/edit/{slug}/add-cycle", include_in_schema=False)
async def add_cycle(slug: str, request: Request, session: Session = Depends(get_session)):
    guard_admin_post(request)
    if not _authed(request):
        return RedirectResponse("/admin/login", status_code=303)
    conf = session.scalars(select(Conference).where(Conference.slug == slug)).first()
    if conf is None:
        return RedirectResponse("/admin/edit", status_code=303)
    form = dict(await request.form())
    name = (form.get("name") or "").strip()
    if not name:
        return _back(slug, "new cycle needs a name")
    edition_id = None
    if form.get("edition_id"):
        try:
            edition_id = int(form["edition_id"])
        except ValueError:
            return _back(slug, "edition id must be a number")
        if not any(e.id == edition_id for e in conf.editions):
            return _back(slug, f"edition {edition_id} does not belong to {conf.acronym}")
    cycle = CfpCycle(conference=conf, edition_id=edition_id, name=name,
                     cycle_type=form.get("cycle_type") or "direct",
                     status=form.get("status") or "announced",
                     last_verified=date.today())
    session.add(cycle)
    session.flush()
    problems: list[str] = []
    _apply_edits(session, cycle, CYCLE_FIELDS_EDIT, form, f"cycle:{cycle.id}", problems)
    session.add(ChangeLog(entity_ref=f"cycle:{cycle.id}", field="created",
                          old_value=None, new_value=name, applied_by="ahmad"))
    session.commit()
    return _back(slug, f"added cycle “{name}”")


@router.post("/edit/{slug}/add-edition", include_in_schema=False)
async def add_edition(slug: str, request: Request, session: Session = Depends(get_session)):
    guard_admin_post(request)
    if not _authed(request):
        return RedirectResponse("/admin/login", status_code=303)
    conf = session.scalars(select(Conference).where(Conference.slug == slug)).first()
    if conf is None:
        return RedirectResponse("/admin/edit", status_code=303)
    form = dict(await request.form())
    try:
        year = int(form.get("year") or "")
    except ValueError:
        return _back(slug, "new edition needs a year")
    label = (form.get("label") or "").strip() or f"{conf.acronym} {year}"
    if any(e.label == label for e in conf.editions):
        return _back(slug, f"edition “{label}” already exists")
    edition = Edition(conference=conf, label=label, year=year, status="announced")
    session.add(edition)
    session.flush()
    problems: list[str] = []
    _apply_edits(session, edition, EDITION_FIELDS_EDIT, form,
                 f"edition:{edition.id}", problems)
    session.add(ChangeLog(entity_ref=f"edition:{edition.id}", field="created",
                          old_value=None, new_value=label, applied_by="ahmad"))
    session.commit()
    return _back(slug, f"added edition {label}")


@router.get("/login", include_in_schema=False)
def login_form(request: Request):
    return templates.TemplateResponse(request, "admin_login.html", {"error": None, "active": "admin"})


@router.post("/login", include_in_schema=False)
def login(request: Request, password: str = Form("")):
    guard_admin_post(request)
    ip = request.client.host if request.client else "?"
    if _rate_limited(ip):
        log.warning("login_blocked ip=%s (rate limit)", ip)
        return templates.TemplateResponse(
            request, "admin_login.html",
            {"error": "Too many attempts — wait a minute.", "active": "admin"},
            status_code=429,
        )
    if password_ok(password):
        log.info("login_ok ip=%s", ip)
        resp = RedirectResponse("/admin", status_code=303)
        resp.set_cookie(
            COOKIE, new_session(), httponly=True, samesite="lax", max_age=SESSION_S,
            secure=bool(settings.domain),  # HTTPS-only cookie once deployed
        )
        return resp
    _record_attempt(ip)
    log.warning("login_fail ip=%s", ip)
    return templates.TemplateResponse(
        request, "admin_login.html", {"error": "Wrong password.", "active": "admin"},
        status_code=401,
    )


@router.post("/logout", include_in_schema=False)
def logout(request: Request):
    guard_admin_post(request)
    end_session(request.cookies.get(COOKIE))
    log.info("logout ip=%s", request.client.host if request.client else "?")
    resp = RedirectResponse("/admin/login", status_code=303)
    resp.delete_cookie(COOKIE, httponly=True, samesite="lax", secure=bool(settings.domain))
    return resp
