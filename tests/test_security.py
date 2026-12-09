"""Security regression tests: request-forgery guards, rate limiting, URL and
HTML escaping of stored data."""
from datetime import date

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker

import app.admin as admin_mod
from app.config import settings
from app.db import get_session
from app.main import app
from app.models import CfpCycle, Conference, Proposal
from app.pages import safe_url
from app.seed import seed


@pytest.fixture()
def env(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path/'t.db'}",
                           connect_args={"check_same_thread": False})
    seed(engine=engine, verbose=False)
    maker = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)

    def override():
        s = maker()
        try:
            yield s
        finally:
            s.close()

    app.dependency_overrides[get_session] = override
    yield maker, TestClient(app)
    app.dependency_overrides.clear()


def test_safe_url_filter():
    assert safe_url("https://acl.org/cfp") == "https://acl.org/cfp"
    assert safe_url("http://acl.org") == "http://acl.org"
    assert safe_url("javascript:alert(1)") == ""
    assert safe_url("data:text/html;base64,xxx") == ""
    assert safe_url("  javascript:alert(1)") == ""
    assert safe_url(None) == ""


def test_cross_origin_admin_post_rejected(env):
    maker, client = env
    with maker() as s:
        cyc = s.scalars(select(CfpCycle)).first()
        cid, old = cyc.id, cyc.submission_deadline
    # cross-site POST (e.g. a malicious page firing at localhost)
    r = client.post(f"/admin/edit/cycle/{cid}",
                    data={"submission_deadline": "2030-01-01"},
                    headers={"Origin": "https://evil.example"},
                    follow_redirects=False)
    assert r.status_code == 403
    # dns-rebinding style: Host we don't serve
    r2 = client.post(f"/admin/edit/cycle/{cid}",
                     data={"submission_deadline": "2030-01-01"},
                     headers={"Host": "evil.example"},
                     follow_redirects=False)
    assert r2.status_code in (400, 403)
    with maker() as s:
        assert s.get(CfpCycle, cid).submission_deadline == old  # unchanged
    # same-origin still works
    r3 = client.post(f"/admin/edit/cycle/{cid}", data={},
                     headers={"Origin": "http://testserver"},
                     follow_redirects=False)
    assert r3.status_code == 303


def test_proposal_decide_guarded(env):
    maker, client = env
    with maker() as s:
        s.add(Proposal(entity_ref="cycle:1", field="submission_deadline",
                       old_value=None, new_value="2030-01-01"))
        s.commit()
        pid = s.scalars(select(Proposal)).first().id
    r = client.post(f"/admin/proposals/{pid}/approve",
                    headers={"Origin": "https://evil.example"},
                    follow_redirects=False)
    assert r.status_code == 403
    with maker() as s:
        assert s.get(Proposal, pid).status == "pending"


def test_login_rate_limit(env, monkeypatch):
    maker, client = env
    monkeypatch.setattr(settings, "admin_password", "s3cret")
    admin_mod.reset_rate_limits()
    for _ in range(5):
        r = client.post("/admin/login", data={"password": "wrong"})
        assert r.status_code == 401
    r = client.post("/admin/login", data={"password": "wrong"})
    assert r.status_code == 429
    # even the RIGHT password is blocked while limited (prevents oracle timing)
    r = client.post("/admin/login", data={"password": "s3cret"})
    assert r.status_code == 429
    admin_mod.reset_rate_limits()
    r = client.post("/admin/login", data={"password": "s3cret"},
                    follow_redirects=False)
    assert r.status_code == 303 and admin_mod.COOKIE in r.headers.get("set-cookie", "")


def test_changes_requires_login_when_password_set(env, monkeypatch):
    _, client = env
    monkeypatch.setattr(settings, "admin_password", "s3cret")
    admin_mod.reset_rate_limits()  # earlier rate-limit tests share the window
    r = client.get("/changes", follow_redirects=False)
    assert r.status_code == 303 and "/admin/login" in r.headers["location"]
    client.post("/admin/login", data={"password": "s3cret"})
    assert client.get("/changes").status_code == 200


def test_changes_not_linked_publicly(env):
    _, client = env
    for path in ("/", "/about", "/map"):
        assert 'href="/changes"' not in client.get(path).text, path


def test_admin_requires_login_when_password_set(env, monkeypatch):
    maker, client = env
    monkeypatch.setattr(settings, "admin_password", "s3cret")
    r = client.get("/admin", follow_redirects=False)
    assert r.status_code == 303 and "/admin/login" in r.headers["location"]


def test_stored_xss_is_escaped(env):
    maker, client = env
    payload = '<script>alert(1)</script>'
    with maker() as s:
        conf = s.scalars(select(Conference).where(Conference.slug == "uai")).first()
        cyc = CfpCycle(conference=conf, edition_id=conf.editions[0].id,
                       name=payload, cycle_type="direct", status="open",
                       submission_deadline=date(2027, 3, 1),
                       cfp_url="javascript:alert(1)",
                       source_url="https://example.org/x")  # makes the name render
        s.add(cyc)
        s.commit()
    page = client.get("/conference/uai").text
    assert payload not in page                      # raw script never rendered
    assert "&lt;script&gt;" in page                 # escaped instead
    assert 'href="javascript:' not in page          # scheme filtered from hrefs
