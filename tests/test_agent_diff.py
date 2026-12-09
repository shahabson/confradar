import json
from datetime import date

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from agent.apply import approve, reject
from agent.diff import build_drafts, confidence
from agent.facts import Fact
from app.models import Base, CfpCycle, ChangeLog, Conference, Edition, Proposal

TODAY = date(2026, 8, 22)


@pytest.fixture()
def session():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    with Session(engine) as s:
        conf = Conference(slug="x", acronym="X", name="X Conf")
        ed = Edition(conference=conf, label="X 2027", year=2027)
        cyc = CfpCycle(conference=conf, edition=ed, name="Cycle 1",
                       submission_deadline=date(2026, 9, 9), status="open")
        s.add_all([conf, ed, cyc])
        s.commit()
        yield s


def _confs(s):
    return {c.slug: c for c in s.scalars(select(Conference)).unique()}


def fact(slug="x", year=2027, **data):
    data.setdefault("label", "main")
    return Fact(slug=slug, kind="cycle", source="feedA", source_url="https://a", year=year, data=data)


def test_no_draft_when_identical(session):
    drafts = build_drafts([fact(submission_deadline=date(2026, 9, 9))], _confs(session), TODAY)
    assert drafts == []


def test_changed_date_yields_draft(session):
    drafts = build_drafts([fact(submission_deadline=date(2026, 9, 16))], _confs(session), TODAY)
    assert len(drafts) == 1
    d = drafts[0]
    assert d.field == "submission_deadline"
    assert d.old_value == "2026-09-09" and d.new_value == "2026-09-16"
    assert confidence(d) == 0.6


def test_corroboration_merges(session):
    f1 = fact(submission_deadline=date(2026, 9, 16))
    f2 = fact(submission_deadline=date(2026, 9, 16))
    f2.source = "feedB"
    drafts = build_drafts([f1, f2], _confs(session), TODAY)
    assert len(drafts) == 1
    assert sorted(drafts[0].sources) == ["feedA", "feedB"]
    assert confidence(drafts[0]) == 0.75


def test_unmatched_cycle_proposes_new(session):
    drafts = build_drafts([fact(submission_deadline=date(2027, 2, 1))], _confs(session), TODAY)
    assert len(drafts) == 1
    assert drafts[0].field == "new_cycle"
    payload = json.loads(drafts[0].new_value)
    assert payload["submission_deadline"] == "2027-02-01"


def test_stale_facts_skipped(session):
    drafts = build_drafts([fact(year=2025, submission_deadline=date(2025, 2, 1))],
                          _confs(session), TODAY)
    assert drafts == []


def test_approve_and_reject_flow(session):
    conf = _confs(session)["x"]
    cyc = conf.cycles[0]
    p1 = Proposal(entity_ref=f"cycle:{cyc.id}", field="submission_deadline",
                  old_value="2026-09-09", new_value="2026-09-16",
                  source_url="https://a", confidence=0.6)
    p2 = Proposal(entity_ref=f"cycle:{cyc.id}", field="notification",
                  old_value=None, new_value="2026-12-01", confidence=0.6)
    session.add_all([p1, p2])
    session.commit()

    approve(session, p1)
    assert cyc.submission_deadline == date(2026, 9, 16)
    assert cyc.last_verified == date.today()
    assert p1.status == "approved"
    log = session.scalars(select(ChangeLog)).all()
    assert len(log) == 1 and log[0].new_value == "2026-09-16"

    reject(session, p2)
    assert p2.status == "rejected"
    assert cyc.notification is None
    assert len(session.scalars(select(ChangeLog)).all()) == 1


def test_approve_new_cycle(session):
    conf = _confs(session)["x"]
    ed = conf.editions[0]
    payload = {"edition_id": ed.id, "name": "cycle 2", "cycle_type": "direct",
               "tz_label": "AoE", "cfp_url": "https://a", "status": "announced",
               "submission_deadline": "2027-02-01"}
    p = Proposal(entity_ref=f"conference:{conf.id}", field="new_cycle",
                 new_value=json.dumps(payload), source_url="https://a")
    session.add(p)
    session.commit()
    approve(session, p)
    session.refresh(ed)
    assert any(c.name == "cycle 2" and c.submission_deadline == date(2027, 2, 1)
               for c in ed.cycles)


def test_already_done_closes_covered_proposals(session):
    from agent.verify import already_done
    conf = session.scalars(select(Conference)).first()
    cyc = session.scalars(select(CfpCycle)).first()
    same = Proposal(entity_ref=f"cycle:{cyc.id}", field="submission_deadline",
                    old_value=None, new_value="2026-09-09")
    other = Proposal(entity_ref=f"cycle:{cyc.id}", field="submission_deadline",
                     old_value=None, new_value="2026-09-16")
    dup_cycle = Proposal(entity_ref=f"conference:{conf.id}", field="new_cycle", old_value=None,
                         new_value=json.dumps({"edition_id": cyc.edition_id,
                                               "submission_deadline": "2026-09-09"}))
    new_cycle = Proposal(entity_ref=f"conference:{conf.id}", field="new_cycle", old_value=None,
                         new_value=json.dumps({"edition_id": cyc.edition_id,
                                               "submission_deadline": "2027-01-15"}))
    assert already_done(session, same) and already_done(session, dup_cycle)
    assert not already_done(session, other) and not already_done(session, new_cycle)
