from datetime import date
from pathlib import Path

from agent.facts import parse_date_range, sub_year_patterns
from agent.sources import ai_deadlines, arr, ccfddl, sec_deadlines

FIX = Path(__file__).parent / "fixtures"
TODAY = date(2026, 8, 22)


def facts_of(facts, kind, slug=None, year=None):
    return [f for f in facts
            if f.kind == kind
            and (slug is None or f.slug == slug)
            and (year is None or f.year == year)]


def test_parse_date_range():
    assert parse_date_range("February 16 - 23, 2027") == (date(2027, 2, 16), date(2027, 2, 23))
    assert parse_date_range("July 27 - August 1, 2025") == (date(2025, 7, 27), date(2025, 8, 1))
    assert parse_date_range("May 17-20", 2027) == (date(2027, 5, 17), date(2027, 5, 20))
    assert parse_date_range("TBD", 2027) == (None, None)


def test_sub_year_patterns_rolls_past_dates():
    # %Y -> current year; a date >60d in the past rolls to next year
    assert sub_year_patterns("%Y-11-30 23:59", TODAY).startswith("2026-11-30")
    assert sub_year_patterns("%Y-05-31 23:59", TODAY).startswith("2027-05-31")


def test_ai_deadlines_acl():
    facts = ai_deadlines.parse((FIX / "ai_acl.yml").read_text(), "acl", "feed://ai")
    c25 = facts_of(facts, "cycle", "acl", 2025)[0]
    assert c25.data["submission_deadline"] == date(2025, 2, 15)
    assert c25.data["commitment_deadline"] == date(2025, 4, 20)
    assert c25.data["tz"] == "AoE"
    assert facts_of(facts, "edition", "acl")  # start/place facts exist


def test_ccfddl_acl():
    facts = ccfddl.parse((FIX / "ccfddl_acl.yml").read_text(), "acl", "feed://ccfddl")
    ranks = facts_of(facts, "rank")
    assert ranks and ranks[0].data["core"] == "A*"
    c23 = facts_of(facts, "cycle", "acl", 2023)[0]
    assert c23.data["abstract_deadline"] == date(2023, 1, 13)
    assert c23.data["submission_deadline"] == date(2023, 1, 20)
    e23 = facts_of(facts, "edition", "acl", 2023)[0]
    assert e23.data["start_date"] == date(2023, 7, 9)
    assert e23.data["city"] == "Toronto"


def test_sec_deadlines():
    text = (FIX / "sec_conferences.yml").read_text()
    facts = sec_deadlines.parse(
        text, {"S&P (Oakland)": "ieee-sp", "PETS": "pets"}, "feed://sec", TODAY
    )
    slugs = {f.slug for f in facts}
    assert slugs == {"ieee-sp", "pets"}  # NotOurConf ignored
    sp = facts_of(facts, "cycle", "ieee-sp")
    assert {f.data["submission_deadline"] for f in sp} == {date(2026, 6, 11), date(2026, 11, 17)}
    sp_ed = facts_of(facts, "edition", "ieee-sp", 2027)[0]
    assert sp_ed.data["start_date"] == date(2027, 5, 17)
    assert sp_ed.data["city"] == "Montreal"
    pets = facts_of(facts, "cycle", "pets")
    assert date(2026, 8, 31) in {f.data["submission_deadline"] for f in pets}


def test_arr_dates():
    facts = arr.parse((FIX / "arr_dates.md").read_text(),
                      {"EMNLP": "emnlp", "EACL": "eacl", "NAACL": "naacl", "ACL": "acl"})
    cycles = facts_of(facts, "cycle", "arr")
    by_label = {f.data["label"]: f for f in cycles}
    aug = by_label["August 2026 cycle"]
    assert aug.data["submission_deadline"] == date(2026, 8, 3)
    assert aug.data["notification"] == date(2026, 10, 8)
    # commitment attached from the venues table (EACL 2027 row)
    assert aug.data.get("commitment_deadline") == date(2026, 10, 11)
    naacl = facts_of(facts, "cycle", "naacl", 2027)[0]
    assert naacl.data["submission_deadline"] == date(2026, 10, 12)
    assert naacl.data["commitment_deadline"] == date(2026, 12, 20)
    # ACL 2027 row has no parseable dates -> no fact
    assert not facts_of(facts, "cycle", "acl")
