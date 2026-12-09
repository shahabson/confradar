"""Manual admin editing + seed export round-trip."""
from datetime import date

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session, sessionmaker

from app.db import get_session
from app.export_seed import export
from app.main import app
from app.models import CfpCycle, ChangeLog, Conference, Edition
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
    yield engine, maker, TestClient(app, client=("127.0.0.1", 50000))  # localhost-only open admin
    app.dependency_overrides.clear()


def test_edit_cycle_field_and_changelog(env):
    engine, maker, client = env
    with maker() as s:
        cyc = s.scalars(select(CfpCycle).join(Conference)
                        .where(Conference.slug == "iclr")).first()
        cid, old_sub = cyc.id, cyc.submission_deadline
    resp = client.post(f"/admin/edit/cycle/{cid}", data={
        "submission_deadline": "2026-09-30", "status": cyc.status,
        "edit_source": "https://example.org/correction",
    }, follow_redirects=False)
    assert resp.status_code == 303 and "saved" in resp.headers["location"]
    with maker() as s:
        cyc2 = s.get(CfpCycle, cid)
        assert cyc2.submission_deadline == date(2026, 9, 30)
        assert cyc2.last_verified == date.today()
        log = s.scalars(select(ChangeLog).where(
            ChangeLog.entity_ref == f"cycle:{cid}")).all()
        assert any(l.field == "submission_deadline"
                   and l.new_value == "2026-09-30"
                   and l.applied_by == "ahmad"
                   and l.source_url == "https://example.org/correction"
                   for l in log)


def test_edit_rejects_bad_date_keeps_old(env):
    engine, maker, client = env
    with maker() as s:
        cyc = s.scalars(select(CfpCycle)).first()
        cid, old = cyc.id, cyc.submission_deadline
    resp = client.post(f"/admin/edit/cycle/{cid}",
                       data={"submission_deadline": "next tuesday"},
                       follow_redirects=False)
    assert "not%20a%20date" in resp.headers["location"] or "not a date" in resp.headers["location"]
    with maker() as s:
        assert s.get(CfpCycle, cid).submission_deadline == old


def test_add_edition_and_cycle(env):
    engine, maker, client = env
    client.post("/admin/edit/uai/add-edition",
                data={"year": "2027", "city": "Oslo"}, follow_redirects=False)
    with maker() as s:
        ed = s.scalars(select(Edition).join(Conference)
                       .where(Conference.slug == "uai", Edition.year == 2027)).first()
        assert ed is not None and ed.city == "Oslo"
        eid = ed.id
    client.post("/admin/edit/uai/add-cycle",
                data={"edition_id": str(eid), "name": "Main track",
                      "submission_deadline": "2027-02-20"}, follow_redirects=False)
    with maker() as s:
        ed = s.get(Edition, eid)
        assert any(c.name == "Main track"
                   and c.submission_deadline == date(2027, 2, 20) for c in ed.cycles)


def test_export_seed_round_trip(env, tmp_path):
    engine, maker, client = env
    # make one manual change, export, reseed a FRESH db from the export
    with maker() as s:
        cyc = s.scalars(select(CfpCycle).join(Conference)
                        .where(Conference.slug == "satml")).first()
        cyc.submission_deadline = date(2026, 10, 1)
        s.commit()
    out = tmp_path / "seed_out"
    assert export(engine=engine, seed_dir=out, verbose=False) >= 22

    engine2 = create_engine(f"sqlite:///{tmp_path/'t2.db'}")
    counts = seed(engine=engine2, seed_dir=out, verbose=False)
    assert counts["conferences"] >= 22
    with Session(engine2) as s2:
        cyc2 = s2.scalars(select(CfpCycle).join(Conference)
                          .where(Conference.slug == "satml")).first()
        assert cyc2.submission_deadline == date(2026, 10, 1)  # edit survived
        # spot-check nested data survived too
        acl = s2.scalars(select(Conference).where(Conference.slug == "acl")).first()
        assert len(acl.editions) >= 5
        assert any(e.acceptance_stats for e in acl.editions)
