"""FastAPI application: server-rendered pages + JSON API."""
from __future__ import annotations

import ipaddress
import logging
import re
import sys
from datetime import date
from pathlib import Path

from fastapi import Depends, FastAPI, HTTPException, Query, Request
from fastapi.responses import PlainTextResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy.orm import Session

from app.config import settings
from app.db import get_session
from app.deadlines import next_deadline, upcoming_deadlines
from app.models import CfpCycle, Conference
from app.admin import router as admin_router
from app.pages import router as pages_router
from app.pages import safe_url as _u
from app.queries import core_rank as _rank
from app.queries import latest_acceptance as _latest_acceptance
from app.queries import load_conferences as _load_conferences

# --- startup checks --------------------------------------------------------
# A deployed site (domain set) must have an admin password: refuse to start
# rather than run with a locked-but-unusable or misconfigured admin.
if settings.domain and not settings.admin_password:
    raise RuntimeError("CONFRADAR_DOMAIN is set but CONFRADAR_ADMIN_PASSWORD is empty: "
                       "set a password (20+ random characters) before starting the site")

# security events (login_ok / login_fail / logout) go to stderr -> docker logs
_seclog = logging.getLogger("confradar.security")
if not _seclog.handlers:
    _h = logging.StreamHandler(sys.stderr)
    _h.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s %(message)s"))
    _seclog.addHandler(_h)
    _seclog.setLevel(logging.INFO)
    _seclog.propagate = False
if settings.admin_password and len(settings.admin_password) < 20:
    _seclog.warning("admin password is shorter than 20 characters: use a long random one")

# /docs and /redoc are off: they load scripts from cdn.jsdelivr.net (and
# /redoc Google Fonts) on the same origin as /admin. /openapi.json stays.
app = FastAPI(title="ConfRadar", version="0.2.0", docs_url=None, redoc_url=None)

# Browser security headers. The site has no inline scripts and no third-party
# assets, so the policy is strict. style-src keeps 'unsafe-inline' for the
# style="..." attributes in a few templates; img-src allows data: for the
# inline SVG favicon.
CSP = ("default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
       "img-src 'self' data:; font-src 'self'; connect-src 'self'; object-src 'none'; "
       "base-uri 'none'; form-action 'self'; frame-ancestors 'none'")
SECURITY_HEADERS = {
    "Content-Security-Policy": CSP,
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "strict-origin-when-cross-origin",
    "Permissions-Policy": "camera=(), microphone=(), geolocation=()",
    "Cross-Origin-Opener-Policy": "same-origin",
    "X-Frame-Options": "DENY",
}


def _parse_networks(raw: str | None) -> list:
    """'134.147.0.0/16, 2a05:3e00::/44' -> ip_network list. A bad entry stops
    the start-up, so a typo can never silently open (or close) the admin."""
    return [ipaddress.ip_network(n, strict=False) for n in re.split(r"[,\s]+", raw or "") if n]


ADMIN_NETWORKS = _parse_networks(settings.admin_networks)


def _admin_path(path: str) -> bool:
    p = path.lower()
    return p == "/admin" or p.startswith("/admin/") or p == "/changes" or p.startswith("/changes/")


def _from_allowed_network(request: Request) -> bool:
    try:
        ip = ipaddress.ip_address(request.client.host if request.client else "")
    except ValueError:
        return False
    return any(ip in net for net in ADMIN_NETWORKS)


@app.middleware("http")
async def security_headers(request: Request, call_next):
    # second line of defence behind Caddy: the admin area only from allowed networks
    if ADMIN_NETWORKS and _admin_path(request.url.path) and not _from_allowed_network(request):
        response = PlainTextResponse(
            "The admin area is only reachable from the RUB network (campus or RUB VPN).",
            status_code=403)
    else:
        response = await call_next(request)
    for k, v in SECURITY_HEADERS.items():
        response.headers.setdefault(k, v)
    if settings.domain:  # HSTS only when served over HTTPS under a real domain
        response.headers.setdefault("Strict-Transport-Security",
                                    "max-age=31536000; includeSubDomains")
    if request.url.path.startswith("/admin") or request.url.path == "/changes":
        response.headers.setdefault("Cache-Control", "no-store")
    return response

app.mount("/static", StaticFiles(directory=str(Path(__file__).resolve().parent / "static")), name="static")
app.include_router(pages_router)
app.include_router(admin_router)


def _cycle_dict(cycle: CfpCycle) -> dict:
    return {
        "name": cycle.name,
        "cycle_type": cycle.cycle_type,
        "abstract_deadline": cycle.abstract_deadline,
        "submission_deadline": cycle.submission_deadline,
        "notification": cycle.notification,
        "camera_ready": cycle.camera_ready,
        "commitment_deadline": cycle.commitment_deadline,
        "tz": cycle.tz_label,
        "status": cycle.status,
        "cfp_url": _u(cycle.cfp_url) or None,
        "source_url": _u(cycle.source_url) or None,
        "last_verified": cycle.last_verified,
    }


@app.get("/healthz")
def healthz() -> dict:
    return {"status": "ok"}


@app.get("/api/conferences")
def list_conferences(
    session: Session = Depends(get_session),
    field: str | None = Query(default=None, description="filter by field tag, e.g. NLP or SEC"),
    rank: str | None = Query(default=None, description="filter by CORE rank, e.g. A*"),
) -> list[dict]:
    today = date.today()
    out = []
    for conf in _load_conferences(session):
        core = _rank(conf)
        if field and field not in (conf.field_tags or []):
            continue
        if rank and (core is None or core["value"] != rank):
            continue
        out.append(
            {
                "slug": conf.slug,
                "acronym": conf.acronym,
                "name": conf.name,
                "kind": conf.kind,
                "field_tags": conf.field_tags,
                "uses_arr": conf.uses_arr,
                "series_url": _u(conf.series_url) or None,
                "core_rank": core,
                "next_deadline": next_deadline(conf, today),
                "latest_acceptance": _latest_acceptance(conf),
                "editions_count": len(conf.editions),
            }
        )
    return out


@app.get("/api/conferences/{slug}")
def conference_detail(slug: str, session: Session = Depends(get_session)) -> dict:
    confs = {c.slug: c for c in _load_conferences(session)}
    conf = confs.get(slug)
    if conf is None:
        raise HTTPException(status_code=404, detail=f"unknown conference: {slug}")
    today = date.today()
    return {
        "slug": conf.slug,
        "acronym": conf.acronym,
        "name": conf.name,
        "kind": conf.kind,
        "field_tags": conf.field_tags,
        "organizer": conf.organizer,
        "series_url": _u(conf.series_url) or None,
        "uses_arr": conf.uses_arr,
        "rankings": [
            {
                "system": r.system,
                "value": r.value,
                "edition": r.system_edition,
                "source_url": _u(r.source_url) or None,
            }
            for r in conf.rankings
        ],
        "next_deadline": next_deadline(conf, today),
        "platform_cycles": [_cycle_dict(c) for c in conf.cycles if c.edition_id is None],
        "editions": [
            {
                "label": e.label,
                "year": e.year,
                "city": e.city,
                "country": e.country,
                "start_date": e.start_date,
                "end_date": e.end_date,
                "status": e.status,
                "website_url": _u(e.website_url) or None,
                "proceedings_venue": e.proceedings_venue,
                "proceedings_url": _u(e.proceedings_url) or None,
                "proceedings_published_on": e.proceedings_published_on,
                "acceptance": [
                    {
                        "track": s.track,
                        "submissions": s.submissions,
                        "accepted": s.accepted,
                        "rate": s.rate,
                        "source_url": _u(s.source_url) or None,
                    }
                    for s in e.acceptance_stats
                ],
                "cycles": [_cycle_dict(c) for c in e.cycles],
            }
            for e in conf.editions
        ],
        "notes": conf.notes,
        "sources": None if conf.sources is None else [u for u in conf.sources if _u(u)],
    }


@app.get("/api/deadlines")
def deadlines(
    session: Session = Depends(get_session),
    within_days: int | None = Query(default=None, ge=1, le=365),
) -> list[dict]:
    return upcoming_deadlines(_load_conferences(session), date.today(), within_days)
