"""Keep tests independent of the developer's local .env: every test starts
with no admin password and no domain (local-dev mode). Tests that need a
password or a domain set them with monkeypatch."""
import pytest

from app.config import settings


@pytest.fixture(autouse=True)
def _clean_settings(monkeypatch):
    monkeypatch.setattr(settings, "admin_password", None)
    monkeypatch.setattr(settings, "domain", None)
