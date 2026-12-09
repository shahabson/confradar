"""ACL Anthology source: parsing, diffing, and applying its proposal types."""
import json
from datetime import date
from pathlib import Path

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from app.models import AcceptanceStat, Base, ChangeLog, Conference, Edition, Proposal

from agent.apply import approve
from agent.diff import build_drafts, confidence
from agent.sources import anthology

FIX = Path(__file__).parent / "fixtures"
TODAY = date(2026, 9, 3)

EACL_XML = (FIX / "anthology_2026.eacl.xml").read_text()
FINDINGS_XML = (FIX / "anthology_2026.findings.xml").read_text()


# --- parsing ---------------------------------------------------------------

def test_parse_collection_proceedings_and_main_count():
    facts = anthology.parse_collection(EACL_XML, "eacl", 2026)
    proc = [f for f in facts if f.kind == "proceedings"]
    stat = [f for f in facts if f.kind == "stat"]
    assert len(proc) == 1 and len(stat) == 1

    p = proc[0]
    assert p.data["proceedings_url"] == "https://aclanthology.org/volumes/2026.eacl-long/"
    assert p.data["proceedings_venue"] == "ACL Anthology"
    # exact release day from the volume's ingest-date, not the nominal month
    assert p.data["proceedings_published_on"] == date(2026, 3, 5)
    assert p.source == "official:aclanthology"

    s = stat[0]
    # long (3) + short (2); the demo volume must NOT be counted
    assert s.data == {"track": "main", "accepted": 5,
                      "note": "papers in ACL Anthology volume(s) 2026.eacl-long+short"}


def test_release_date_falls_back_to_month_without_ingest_date():
    xml = EACL_XML.replace(' ingest-date="2026-03-05"', "")
    facts = anthology.parse_collection(xml, "eacl", 2026)
    p = [f for f in facts if f.kind == "proceedings"][0]
    assert p.data["proceedings_published_on"] == date(2026, 3, 1)


def test_parse_findings_counts_only_the_requested_venue():
    facts = anthology.parse_findings(FINDINGS_XML, "eacl", 2026, "eacl")
    assert len(facts) == 1
    assert facts[0].data["track"] == "findings"
    assert facts[0].data["accepted"] == 4
    assert facts[0].source_url == "https://aclanthology.org/volumes/2026.findings-eacl/"
    # a venue with no findings volume that year -> nothing
    assert anthology.parse_findings(FINDINGS_XML, "naacl", 2026, "naacl") == []


def test_month_parsing_variants():
    assert anthology._month_num("March") == 3
    assert anthology._month_num("mar") == 3
    assert anthology._month_num("11") == 11
    assert anthology._month_num("July-August") == 7
    assert anthology._month_num(None) is None
    assert anthology._month_num("someday") is None


# --- diff ------------------------------------------------------------------

def _conf(**edition_kwargs) -> Conference:
    conf = Conference(slug="eacl", acronym="EACL", name="EACL", kind="conference",
                      field_tags=["NLP"], is_active=True)
    ed = Edition(conference=conf, label="EACL 2026", year=2026,
                 status="completed", **edition_kwargs)
    conf.editions.append(ed)
    return conf


def test_diff_proposes_missing_proceedings_and_stat():
    conf = _conf()
    facts = anthology.parse_collection(EACL_XML, "eacl", 2026)
    facts += anthology.parse_findings(FINDINGS_XML, "eacl", 2026, "eacl")
    drafts = build_drafts(facts, {"eacl": conf}, TODAY)
    fields = {d.field for d in drafts}
    assert fields == {"proceedings_url", "proceedings_venue",
                      "proceedings_published_on", "new_stat"}
    # two new stats: main + findings
    assert sum(1 for d in drafts if d.field == "new_stat") == 2
    # anthology counts as an official source -> confidence boost
    assert all(confidence(d) >= 0.8 for d in drafts)


def test_diff_is_silent_when_db_already_matches():
    conf = _conf(proceedings_url="https://aclanthology.org/volumes/2026.eacl-long/",
                 proceedings_venue="ACL Anthology",
                 proceedings_published_on=date(2026, 3, 15))  # same month = same
    ed = conf.editions[0]
    ed.acceptance_stats.append(AcceptanceStat(track="main", accepted=5, submissions=2200, rate=0.2))
    ed.acceptance_stats.append(AcceptanceStat(track="findings", accepted=4))
    facts = anthology.parse_collection(EACL_XML, "eacl", 2026)
    facts += anthology.parse_findings(FINDINGS_XML, "eacl", 2026, "eacl")
    assert build_drafts(facts, {"eacl": conf}, TODAY) == []


def test_diff_proposes_accepted_on_existing_stat():
    conf = _conf()
    conf.editions[0].acceptance_stats.append(
        AcceptanceStat(id=7, track="main", accepted=None, submissions=2200))
    facts = anthology.parse_collection(EACL_XML, "eacl", 2026)
    drafts = [d for d in build_drafts(facts, {"eacl": conf}, TODAY) if d.field == "accepted"]
    assert len(drafts) == 1
    assert drafts[0].entity_ref == "stat:7"
    assert drafts[0].old_value is None and drafts[0].new_value == "5"


def test_diff_keeps_existing_anthology_event_links():
    """An event-page link is as good as a volume link — no churn proposal."""
    conf = _conf(proceedings_url="https://aclanthology.org/events/eacl-2026",
                 proceedings_venue="ACL Anthology",
                 proceedings_published_on=date(2026, 3, 1))
    facts = anthology.parse_collection(EACL_XML, "eacl", 2026)
    drafts = build_drafts(facts, {"eacl": conf}, TODAY)
    assert all(d.field != "proceedings_url" for d in drafts)


def test_diff_tolerates_withdrawal_drift_but_flags_real_gaps():
    """accepted 5 vs stored 7 (small) -> silent; vs stored 50 (way off) -> proposed."""
    conf = _conf()
    conf.editions[0].acceptance_stats.append(AcceptanceStat(id=1, track="main", accepted=7))
    facts = anthology.parse_collection(EACL_XML, "eacl", 2026)
    assert [d for d in build_drafts(facts, {"eacl": conf}, TODAY) if d.field == "accepted"] == []

    conf2 = _conf()
    conf2.editions[0].acceptance_stats.append(AcceptanceStat(id=2, track="main", accepted=50))
    drafts = [d for d in build_drafts(facts, {"eacl": conf2}, TODAY) if d.field == "accepted"]
    assert len(drafts) == 1 and drafts[0].new_value == "5"


def test_diff_ignores_ancient_years():
    conf = _conf()
    conf.editions[0].year = 2020
    facts = anthology.parse_collection(EACL_XML, "eacl", 2020)
    assert build_drafts(facts, {"eacl": conf}, TODAY) == []


def test_unranked_core_values_never_proposed_or_shown():
    from app.models import RankingSnapshot
    from app.queries import core_rank
    from agent.facts import Fact

    conf = _conf()
    # feed says "N" (= not ranked) -> no proposal, ever
    fact = Fact(slug="eacl", kind="rank", source="ccfddl", source_url="u",
                data={"core": "N"})
    assert build_drafts([fact], {"eacl": conf}, TODAY) == []
    # and even if an "N" snapshot exists in the DB, the site shows no badge
    conf.rankings.append(RankingSnapshot(system="CORE", value="N",
                                         system_edition="community feeds 2026"))
    assert core_rank(conf) is None
    conf.rankings.insert(0, RankingSnapshot(system="CORE", value="A",
                                            system_edition="ICORE2026"))
    assert core_rank(conf)["value"] == "A"


# --- TACL (journal volumes) ------------------------------------------------

TACL_XML = (FIX / "anthology_2025.tacl.xml").read_text()


def _tacl(**edition_kwargs) -> Conference:
    conf = Conference(slug="tacl", acronym="TACL", name="TACL", kind="journal",
                      field_tags=["NLP"], is_active=True)
    if edition_kwargs:
        conf.editions.append(Edition(conference=conf, **edition_kwargs))
    return conf


def test_parse_journal_completed_year_carries_article_count():
    facts = anthology.parse_journal(TACL_XML, "tacl", 2025, today=date(2026, 9, 3))
    assert len(facts) == 1
    d = facts[0].data
    assert d["proceedings_url"] == "https://aclanthology.org/volumes/2025.tacl-1/"
    assert d["journal_volume"] == "13"
    assert d["track"] == "articles" and d["accepted"] == 3


def test_parse_journal_current_year_has_no_count_yet():
    facts = anthology.parse_journal(TACL_XML, "tacl", 2025, today=date(2025, 9, 3))
    assert "accepted" not in facts[0].data  # volume still filling


def test_diff_proposes_new_volume_edition_with_bundled_stat():
    conf = _tacl()
    facts = anthology.parse_journal(TACL_XML, "tacl", 2025, today=TODAY)
    drafts = build_drafts(facts, {"tacl": conf}, TODAY)
    assert len(drafts) == 1 and drafts[0].field == "new_edition"
    payload = json.loads(drafts[0].new_value)
    assert payload["label"] == "TACL 2025 (Vol. 13)"
    assert payload["status"] == "completed"
    assert payload["proceedings_venue"] == "ACL Anthology"
    assert payload["stat"] == {"track": "articles", "accepted": 3,
                               "note": "articles in ACL Anthology volume 2025.tacl-1"}


def test_diff_fills_existing_volume_edition():
    conf = _tacl(label="TACL 2025 (Vol. 13)", year=2025, status="completed")
    facts = anthology.parse_journal(TACL_XML, "tacl", 2025, today=TODAY)
    drafts = build_drafts(facts, {"tacl": conf}, TODAY)
    assert {d.field for d in drafts} == {"proceedings_url", "proceedings_venue", "new_stat"}


def test_approve_new_edition_creates_volume_and_stat(db_session):
    conf = Conference(slug="tacl", acronym="TACL", name="TACL", kind="journal",
                      field_tags=["NLP"], is_active=True)
    db_session.add(conf)
    db_session.commit()
    payload = {"label": "TACL 2025 (Vol. 13)", "year": 2025, "status": "completed",
               "proceedings_url": "https://aclanthology.org/volumes/2025.tacl-1/",
               "proceedings_venue": "ACL Anthology",
               "stat": {"track": "articles", "accepted": 3, "note": "counted"}}
    p = Proposal(entity_ref=f"conference:{conf.id}", field="new_edition",
                 new_value=json.dumps(payload, sort_keys=True),
                 source_url="https://aclanthology.org/volumes/2025.tacl-1/")
    db_session.add(p)
    db_session.commit()
    approve(db_session, p, actor="agent-test")

    ed = db_session.scalars(select(Edition)).one()
    assert ed.label == "TACL 2025 (Vol. 13)"
    assert ed.proceedings_url.endswith("2025.tacl-1/")
    stat = db_session.scalars(select(AcceptanceStat)).one()
    assert (stat.track, stat.accepted, stat.rate) == ("articles", 3, None)


# --- apply -----------------------------------------------------------------

@pytest.fixture()
def db_session(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path/'a.db'}")
    Base.metadata.create_all(engine)
    with Session(engine) as session:
        yield session


def test_approve_new_stat_and_accepted(db_session):
    conf = Conference(slug="eacl", acronym="EACL", name="EACL", kind="conference",
                      field_tags=["NLP"], is_active=True)
    ed = Edition(conference=conf, label="EACL 2026", year=2026, status="completed")
    db_session.add_all([conf, ed])
    db_session.commit()

    p1 = Proposal(entity_ref=f"edition:{ed.id}", field="new_stat",
                  new_value='{"accepted": 5, "note": "counted", "track": "main"}',
                  source_url="https://aclanthology.org/volumes/2026.eacl-long/")
    db_session.add(p1)
    db_session.commit()
    approve(db_session, p1, actor="agent-test")

    stat = db_session.scalars(select(AcceptanceStat)).one()
    assert (stat.track, stat.accepted, stat.submissions, stat.rate) == ("main", 5, None, None)
    assert stat.source_url.endswith("2026.eacl-long/")

    # now the accepted count changes AND submissions are known -> rate recomputed
    stat.submissions = 20
    db_session.commit()
    p2 = Proposal(entity_ref=f"stat:{stat.id}", field="accepted", old_value="5", new_value="6")
    db_session.add(p2)
    db_session.commit()
    approve(db_session, p2, actor="agent-test")
    assert stat.accepted == 6 and stat.rate == 30.0

    logs = list(db_session.scalars(select(ChangeLog)))
    assert len(logs) == 2 and all(l.applied_by == "agent-test" for l in logs)


def test_approve_proceedings_fields(db_session):
    conf = Conference(slug="eacl", acronym="EACL", name="EACL", kind="conference",
                      field_tags=["NLP"], is_active=True)
    ed = Edition(conference=conf, label="EACL 2026", year=2026, status="completed")
    db_session.add_all([conf, ed])
    db_session.commit()

    for f, v in [("proceedings_url", "https://aclanthology.org/volumes/2026.eacl-long/"),
                 ("proceedings_venue", "ACL Anthology"),
                 ("proceedings_published_on", "2026-03-01")]:
        p = Proposal(entity_ref=f"edition:{ed.id}", field=f, new_value=v)
        db_session.add(p)
        db_session.commit()
        approve(db_session, p, actor="agent-test")

    assert ed.proceedings_url.endswith("2026.eacl-long/")
    assert ed.proceedings_venue == "ACL Anthology"
    assert ed.proceedings_published_on == date(2026, 3, 1)
