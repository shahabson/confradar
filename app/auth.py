"""Shared admin-session check.

Used by the /admin pages and by the admin-only /changes page. Single-user
model:

- Production (CONFRADAR_ADMIN_PASSWORD set): logging in issues a random
  session token, kept in this process's memory with an expiry. Logging out
  (or a restart) ends it. A copied cookie stops working after logout or
  expiry, and it says nothing about the password.
- Local development (no password AND no CONFRADAR_DOMAIN): the admin is
  open, but only to requests from this machine (loopback) that did not come
  through a proxy. Anything else fails closed, so a lost or broken env file
  on the server locks the admin instead of opening it.

The site runs as one uvicorn process, so an in-memory session store is
enough. With several workers, sessions would need a shared store.
"""
from __future__ import annotations

import hmac
import secrets
import time

from fastapi import Request

from app.config import settings

COOKIE = "confradar_admin"
SESSION_S = settings.session_hours * 3600
LOOPBACK = {"127.0.0.1", "::1", "localhost"}

_sessions: dict[str, float] = {}  # token -> expiry (unix time)


def _prune(now: float) -> None:
    for tok, exp in list(_sessions.items()):
        if exp <= now:
            del _sessions[tok]


def new_session() -> str:
    now = time.time()
    _prune(now)
    tok = secrets.token_urlsafe(32)
    _sessions[tok] = now + SESSION_S
    return tok


def end_session(token: str | None) -> None:
    if token:
        _sessions.pop(token, None)


def open_mode(request: Request) -> bool:
    """No password: open only for local development on this machine."""
    if settings.admin_password or settings.domain:
        return False
    if "x-forwarded-for" in request.headers:  # came through a proxy
        return False
    host = request.client.host if request.client else ""
    return host in LOOPBACK


def is_admin(request: Request) -> bool:
    if not settings.admin_password:
        return open_mode(request)
    exp = _sessions.get(request.cookies.get(COOKIE, ""))
    if exp is None:
        return False
    if exp <= time.time():
        _sessions.pop(request.cookies.get(COOKIE, ""), None)
        return False
    return True


def password_ok(given: str) -> bool:
    """Constant-time compare on bytes (str compare_digest fails on non-ASCII)."""
    if not settings.admin_password:
        return False
    return hmac.compare_digest(given.encode("utf-8"),
                               settings.admin_password.encode("utf-8"))
