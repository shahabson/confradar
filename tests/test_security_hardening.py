"""Regression tests for the Dec 2026 security pass (phases 1 and 2):
security headers, API docs off, server-side sessions + logout, fail-closed
admin, byte-safe password check, rate limits, input and URL validation."""
import json
import os
import subprocess
import sys
import time
from datetime import date
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker

import app.admin as admin_mod
import app.auth as auth_mod
from app.config import settings
from app.db import get_session
from app.main import app
from app.models import CfpCycle, Conference, Edition, Proposal
from app.seed import seed

LOCAL = ("127.0.0.1", 50000)
REMOTE = ("203.0.113.7", 50000)
ORIGIN = {"Origin": "http://testserver"}


@pytest.fixture()
def maker(tmp_path, monkeypatch):
    engine = create_engine(f"sqlite:///{tmp_path/'t.db'}",
                           connect_args={"check_same_thread": False})
    seed(engine=engine, verbose=False)
    mk = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)

    def override():
        s = mk()
        try:
            yield s
        finally:
            s.close()

    app.dependency_overrides[get_session] = override
    monkeypatch.setattr(settings, "admin_password", None)
    monkeypatch.setattr(settings, "domain", None)
    admin_mod.reset_rate_limits()
    auth_mod._sessions.clear()
    yield mk
    app.dependency_overrides.clear()
    admin_mod.reset_rate_limits()
    auth_mod._sessions.clear()


def _login(client, pw="s3cret-password"):
    return client.post("/admin/login", data={"password": pw}, headers=ORIGIN,
                       follow_redirects=False)


# --- F1 headers / F2 docs / F14 ----------------------------------------------

def test_security_headers_on_pages_static_and_api(maker):
    c = TestClient(app, client=LOCAL)
    for path in ("/", "/map", "/conference/acl", "/static/app.js", "/api/conferences",
                 "/admin/login", "/nope"):
        h = c.get(path).headers
        csp = h.get("content-security-policy", "")
        assert "script-src 'self'" in csp and "frame-ancestors 'none'" in csp, path
        assert h.get("x-content-type-options") == "nosniff", path
        assert h.get("x-frame-options") == "DENY", path
        assert "strict-transport-security" not in h, path  # no domain -> no HSTS


def test_hsts_and_no_store(maker, monkeypatch):
    monkeypatch.setattr(settings, "domain", "testserver")
    monkeypatch.setattr(settings, "admin_password", "s3cret-password")
    c = TestClient(app, client=LOCAL)
    assert "max-age=31536000" in c.get("/").headers["strict-transport-security"]
    assert c.get("/admin/login").headers.get("cache-control") == "no-store"
    assert "no-store" not in c.get("/").headers.get("cache-control", "")


def test_api_docs_off_spec_kept(maker):
    c = TestClient(app, client=LOCAL)
    assert c.get("/docs").status_code == 404
    assert c.get("/redoc").status_code == 404
    spec = c.get("/openapi.json")
    assert spec.status_code == 200
    assert not any(p.startswith("/admin") for p in spec.json()["paths"])


def test_dockerfile_hides_server_header():
    text = (Path(__file__).resolve().parent.parent / "Dockerfile").read_text()
    assert "--no-server-header" in text


# --- F6 fail-closed admin ---------------------------------------------------

def test_open_admin_only_for_local_dev(maker, monkeypatch):
    assert TestClient(app, client=LOCAL).get("/admin", follow_redirects=False).status_code == 200
    # not from this machine
    r = TestClient(app, client=REMOTE).get("/admin", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/admin/login"
    # came through a proxy (Caddy adds X-Forwarded-For)
    r = TestClient(app, client=LOCAL).get("/admin", headers={"X-Forwarded-For": "127.0.0.1"},
                                          follow_redirects=False)
    assert r.status_code == 303
    # a domain is set (deployed) but the password is missing
    monkeypatch.setattr(settings, "domain", "testserver")
    assert TestClient(app, client=LOCAL).get("/changes", follow_redirects=False).status_code == 303


def test_site_refuses_to_start_with_domain_but_no_password(tmp_path):
    env = {k: v for k, v in os.environ.items() if not k.startswith("CONFRADAR_")}
    env.update(CONFRADAR_DOMAIN="example.org", CONFRADAR_DB_PATH=str(tmp_path / "x.db"),
               PYTHONPATH=str(Path(__file__).resolve().parent.parent))
    r = subprocess.run([sys.executable, "-c", "import app.main"], env=env, cwd=tmp_path,
                       capture_output=True, text=True)
    assert r.returncode != 0 and "CONFRADAR_ADMIN_PASSWORD" in r.stderr


# --- F3 sessions --------------------------------------------------------------

def test_sessions_random_expire_and_logout(maker, monkeypatch):
    monkeypatch.setattr(settings, "admin_password", "s3cret-password")
    c1, c2 = TestClient(app, client=LOCAL), TestClient(app, client=LOCAL)
    r1, r2 = _login(c1), _login(c2)
    assert r1.status_code == r2.status_code == 303
    t1, t2 = r1.cookies.get(auth_mod.COOKIE), r2.cookies.get(auth_mod.COOKIE)
    assert t1 and t2 and t1 != t2                         # random per login
    assert f"Max-Age={8 * 3600}" in r1.headers["set-cookie"]
    assert "HttpOnly" in r1.headers["set-cookie"] and "samesite=lax" in r1.headers["set-cookie"].lower()
    assert c1.get("/admin", follow_redirects=False).status_code == 200
    # the header shows a log-out button on admin pages only
    assert 'action="/admin/logout"' in c1.get("/admin").text
    assert 'action="/admin/logout"' not in c1.get("/").text
    # log out: the copied cookie is dead, the other device stays logged in
    stolen = TestClient(app, client=REMOTE, cookies={auth_mod.COOKIE: t1})
    assert stolen.get("/admin", follow_redirects=False).status_code == 200
    r = c1.post("/admin/logout", headers=ORIGIN, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/admin/login"
    assert stolen.get("/admin", follow_redirects=False).status_code == 303
    assert c2.get("/admin", follow_redirects=False).status_code == 200
    # expiry
    auth_mod._sessions[t2] = time.time() - 1
    assert c2.get("/admin", follow_redirects=False).status_code == 303
    # a forged cookie is refused
    forged = TestClient(app, client=LOCAL, cookies={auth_mod.COOKIE: "x" * 43})
    assert forged.get("/admin", follow_redirects=False).status_code == 303


def test_logout_cross_origin_rejected(maker, monkeypatch):
    monkeypatch.setattr(settings, "admin_password", "s3cret-password")
    c = TestClient(app, client=LOCAL)
    _login(c)
    r = c.post("/admin/logout", headers={"Origin": "https://evil.example"}, follow_redirects=False)
    assert r.status_code == 403
    assert c.get("/admin", follow_redirects=False).status_code == 200


def test_non_ascii_password(maker, monkeypatch):
    monkeypatch.setattr(settings, "admin_password", "pässwört-ü-12345678901")
    c = TestClient(app, client=LOCAL, raise_server_exceptions=False)
    assert _login(c, "pässwört").status_code == 401          # was a 500
    admin_mod.reset_rate_limits()
    assert _login(c, "pässwört-ü-12345678901").status_code == 303


# --- F9 rate limits -----------------------------------------------------------

def test_global_rate_limit_and_pruning(maker, monkeypatch):
    monkeypatch.setattr(settings, "admin_password", "s3cret-password")
    for i in range(admin_mod.GLOBAL_MAX):
        admin_mod._record_attempt(f"198.51.100.{i % 250}")
    assert _login(TestClient(app, client=LOCAL)).status_code == 429
    admin_mod.reset_rate_limits()
    admin_mod._attempts["192.0.2.1"] = admin_mod.deque([time.monotonic() - 3600])
    admin_mod._prune_attempts(time.monotonic())
    assert "192.0.2.1" not in admin_mod._attempts             # old IPs are dropped


# --- F8 input + URL validation ----------------------------------------------

def test_add_cycle_edition_id_checked(maker):
    c = TestClient(app, client=LOCAL, raise_server_exceptions=False)
    with maker() as s:
        ndss_ed = s.scalars(select(Edition).join(Conference).where(Conference.slug == "ndss")).first().id
    r = c.post("/admin/edit/acl/add-cycle", data={"name": "bad", "edition_id": "abc"},
               headers=ORIGIN, follow_redirects=False)
    assert r.status_code == 303 and "must%20be%20a%20number" in r.headers["location"]
    r = c.post("/admin/edit/acl/add-cycle", data={"name": "cross", "edition_id": str(ndss_ed)},
               headers=ORIGIN, follow_redirects=False)
    assert r.status_code == 303 and "does%20not%20belong" in r.headers["location"]
    with maker() as s:
        assert s.scalars(select(CfpCycle).where(CfpCycle.name.in_(["bad", "cross"]))).first() is None


def test_url_fields_validated_on_edit(maker):
    c = TestClient(app, client=LOCAL)
    with maker() as s:
        cyc = s.scalars(select(CfpCycle)).first()
        cid, old = cyc.id, cyc.cfp_url
    r = c.post(f"/admin/edit/cycle/{cid}",
               data={"cfp_url": "javascript:alert(1)", "edit_source": "javascript:x",
                     "notification": "2031-01-01"},
               headers=ORIGIN, follow_redirects=False)
    assert r.status_code == 303 and "cfp_url" in r.headers["location"]
    with maker() as s:
        cyc = s.get(CfpCycle, cid)
        assert cyc.cfp_url == old                       # bad URL not stored
        assert cyc.notification == date(2031, 1, 1)    # the valid field still saved
    # a good URL still works
    c.post(f"/admin/edit/cycle/{cid}", data={"cfp_url": "https://example.org/cfp"}, headers=ORIGIN)
    with maker() as s:
        assert s.get(CfpCycle, cid).cfp_url == "https://example.org/cfp"


def test_agent_apply_drops_bad_urls(maker):
    from agent.apply import approve

    with maker() as s:
        conf = s.scalars(select(Conference).where(Conference.slug == "uai")).first()
        ed = conf.editions[0]
        p1 = Proposal(entity_ref=f"conference:{conf.id}", field="new_cycle",
                      old_value=None, source_url="javascript:alert(1)",
                      new_value=json.dumps({"name": "evil", "edition_id": ed.id,
                                            "submission_deadline": "2031-02-01",
                                            "cfp_url": "javascript:alert(1)"}))
        s.add(p1)
        s.commit()
        approve(s, p1)
        cyc = s.scalars(select(CfpCycle).where(CfpCycle.name == "evil")).one()
        assert cyc.cfp_url is None and cyc.source_url is None
        assert cyc.submission_deadline == date(2031, 2, 1)
        p2 = Proposal(entity_ref=f"edition:{ed.id}", field="proceedings_url",
                      old_value=None, new_value="data:text/html,x")
        s.add(p2)
        s.commit()
        pid = p2.id
        with pytest.raises(ValueError):
            approve(s, p2)
    # through the admin UI: no 500, proposal stays pending
    c = TestClient(app, client=LOCAL, raise_server_exceptions=False)
    r = c.post(f"/admin/proposals/{pid}/approve", headers=ORIGIN, follow_redirects=False)
    assert r.status_code == 303
    with maker() as s:
        assert s.get(Proposal, pid).status == "pending"


def test_api_never_returns_non_http_links(maker):
    with maker() as s:
        conf = s.scalars(select(Conference).where(Conference.slug == "uai")).first()
        conf.series_url = "javascript:alert(1)"
        conf.editions[0].proceedings_url = "data:text/html,x"
        s.commit()
    body = TestClient(app, client=LOCAL).get("/api/conferences/uai").text
    assert "javascript:" not in body and "data:text" not in body


# --- admin area only from allowed networks (RUB) ------------------------------

RUB_NETS = "134.147.0.0/16, 185.73.20.0/22 192.35.72.0/24 2a05:3e00::/44"


def test_admin_only_from_allowed_networks(maker, monkeypatch):
    import app.main as main_mod

    monkeypatch.setattr(main_mod, "ADMIN_NETWORKS", main_mod._parse_networks(RUB_NETS))
    monkeypatch.setattr(settings, "admin_password", "s3cret-password")
    outside = TestClient(app, client=("203.0.113.7", 1))
    for path in ("/admin", "/admin/", "/admin/login", "/admin/edit", "/admin/edit/acl",
                 "/changes", "/ADMIN/login"):
        r = outside.get(path, follow_redirects=False)
        assert r.status_code == 403 and "RUB network" in r.text, path
        assert "content-security-policy" in r.headers            # headers still set
    assert _login(outside).status_code == 403                    # no guessing from outside
    assert outside.post("/admin/logout", headers=ORIGIN).status_code == 403
    # public pages are not affected
    for path in ("/", "/map", "/about", "/conference/acl", "/api/conferences", "/healthz"):
        assert outside.get(path).status_code == 200, path
    # campus / VPN addresses, IPv4 and IPv6, reach the normal login
    for ip in ("134.147.10.20", "185.73.21.5", "192.35.72.9", "2a05:3e00:c:5::1234"):
        inside = TestClient(app, client=(ip, 1))
        assert inside.get("/admin/login").status_code == 200, ip
        assert inside.get("/admin", follow_redirects=False).headers["location"] == "/admin/login"
    inside = TestClient(app, client=("134.147.10.20", 1))
    assert _login(inside).status_code == 303
    assert inside.get("/admin", follow_redirects=False).status_code == 200


def test_admin_networks_unset_means_no_limit(maker, monkeypatch):
    import app.main as main_mod

    monkeypatch.setattr(main_mod, "ADMIN_NETWORKS", [])
    monkeypatch.setattr(settings, "admin_password", "s3cret-password")
    assert TestClient(app, client=("203.0.113.7", 1)).get("/admin/login").status_code == 200


def test_admin_networks_typo_stops_startup():
    import app.main as main_mod

    with pytest.raises(ValueError):
        main_mod._parse_networks("134.147.0.0/16, 134.147.0/16x")
