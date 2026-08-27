"""Shared admin-session check.

Used by the /admin pages and by the admin-only /changes page. Single-user
model: with CONFRADAR_ADMIN_PASSWORD unset the admin is open (fine for
localhost development); when set, a signed session cookie is required.
"""
from __future__ import annotations

import hashlib
import hmac

from fastapi import Request

from app.config import settings

COOKIE = "confradar_admin"


def admin_token() -> str:
    assert settings.admin_password
    return hmac.new(settings.admin_password.encode(), b"confradar-admin",
                    hashlib.sha256).hexdigest()


def is_admin(request: Request) -> bool:
    if not settings.admin_password:
        return True
    return hmac.compare_digest(request.cookies.get(COOKIE, ""), admin_token())
