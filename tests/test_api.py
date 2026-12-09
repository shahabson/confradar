"""API tests against a temp database seeded from the real data/seed files."""
from datetime import date

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.db import get_session
from app.main import app
from app.seed import seed


@pytest.fixture(scope="session")
def client(tmp_path_factory):
    db_file = tmp_path_factory.mktemp("db") / "test.db"
    engine = create_engine(f"sqlite:///{db_file}", connect_args={"check_same_thread": False})
    seed(engine=engine, verbose=False)
    test_sessionmaker = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)

    def override():
        s = test_sessionmaker()
        try:
            yield s
        finally:
            s.close()

    app.dependency_overrides[get_session] = override
    yield TestClient(app, client=("127.0.0.1", 50000))  # local dev: open admin is localhost-only
    app.dependency_overrides.clear()


def test_healthz(client):
    assert client.get("/healthz").json() == {"status": "ok"}


def test_conferences_list(client):
    rows = client.get("/api/conferences").json()
    slugs = {r["slug"] for r in rows}
    assert len(rows) >= 20
    for expected in ["acl", "emnlp", "neurips", "iclr", "ieee-sp", "pets", "arr", "tacl"]:
        assert expected in slugs, f"missing {expected}"


def test_field_filter(client):
    sec = client.get("/api/conferences", params={"field": "SEC"}).json()
    assert {r["slug"] for r in sec} >= {"ieee-sp", "usenix-security", "ccs", "ndss", "pets", "satml"}
    assert all("SEC" in r["field_tags"] for r in sec)


def test_conference_detail_acl(client):
    acl = client.get("/api/conferences/acl").json()
    assert acl["uses_arr"] is True
    assert len(acl["editions"]) >= 4
    completed = [e for e in acl["editions"] if e["status"] == "completed"]
    assert any(e["acceptance"] for e in completed)
    assert client.get("/api/conferences/nope").status_code == 404


def test_arr_platform_cycles(client):
    arr = client.get("/api/conferences/arr").json()
    assert arr["kind"] == "platform"
    assert len(arr["platform_cycles"]) >= 3


def test_deadlines_sorted_future(client):
    rows = client.get("/api/deadlines").json()
    assert rows, "expected at least one upcoming deadline"
    dates = [r["date"] for r in rows]
    assert dates == sorted(dates)
    assert all(r["days_left"] >= 0 for r in rows)
    # spot-check a known near-term deadline exists (USENIX Security '27 cycle 1)
    assert any(r["conference"] == "usenix-security" for r in rows)


def test_pages_render(client):
    home = client.get("/")
    assert home.status_code == 200
    assert "ConfRadar" in home.text and "USENIX Security" in home.text
    assert "chip-red" in home.text or "chip-amber" in home.text  # urgency chips present

    acl = client.get("/conference/acl")
    assert acl.status_code == 200
    assert "submits via ARR" in acl.text and "Editions" in acl.text
    assert "<svg" in acl.text  # trend chart rendered

    assert client.get("/conference/nope-page").status_code == 404
    assert "No changes recorded yet" in client.get("/changes").text
    assert "Anywhere on Earth" in client.get("/about").text

    css = client.get("/static/styles.css")
    assert css.status_code == 200 and "Archivo" in css.text
    assert "[hidden]" in css.text  # regression: filters hide rows via the hidden attribute
