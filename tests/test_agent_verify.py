"""The second check: noise rules, quote gates, verdicts, policy. LLM mocked."""
import json
from types import SimpleNamespace

from agent.diff import Draft
from agent.sources import sec_deadlines
from agent.verify import (
    CONFIRMED,
    CONTRADICTED,
    NO_PAGE,
    NOT_FOUND,
    TRUSTED,
    Verdict,
    apply_rules,
    check_quotes,
    decide,
    value_in,
    verify_drafts,
)

PAGE = """ICML 2027 Call for Papers.
Abstract submission deadline: January 14, 2027 (AoE).
Full paper submission deadline: Jan 22, 2027.
The conference will take place August 2–4, 2027 at Riocentro, Rio de Janeiro, Brazil."""


def draft(field="submission_deadline", new="2027-01-22", old=None, sources=("ccfddl",),
          slug="icml", entity="cycle:1", evidence=None):
    return Draft(entity_ref=entity, field=field, old_value=old, new_value=new,
                 context=f"ICML · {field}", sources=list(sources),
                 source_urls=["https://feed"], evidence=evidence, slug=slug)


CONFS = {"icml": SimpleNamespace(acronym="ICML", uses_arr=False),
         "acl": SimpleNamespace(acronym="ACL", uses_arr=True)}


def fake_client(verdicts):
    calls = []

    def create(**kw):
        calls.append(kw)
        return SimpleNamespace(content=[SimpleNamespace(
            type="tool_use", input={"verdicts": verdicts})])

    return SimpleNamespace(messages=SimpleNamespace(create=create)), calls


# --- quote gates -----------------------------------------------------------------

def test_value_in_handles_common_date_forms():
    assert value_in("submission_deadline", "2027-01-22", "Full paper deadline: Jan 22, 2027")
    assert value_in("abstract_deadline", "2027-01-14", "January 14th, 2027")
    assert value_in("end_date", "2027-08-04", "August 2–4, 2027")
    assert value_in("submission_deadline", "2027-01-04", "due 04.01.2027")
    assert not value_in("submission_deadline", "2027-01-22", "Jan 21, 2027")
    assert not value_in("submission_deadline", "2027-01-22", "Feb 22, 2027")


def test_value_in_numbers_and_text():
    assert value_in("accepted", "2704", "2,704 papers were accepted")
    assert not value_in("accepted", "2704", "27040 papers")
    assert value_in("city", "Montreal", "held in Montréal, Canada")


def test_check_quotes_rejects_invented_or_irrelevant_quotes():
    values = [("submission_deadline", "2027-01-22")]
    assert check_quotes(values, ["Full paper submission deadline: Jan 22, 2027."], PAGE)
    assert not check_quotes(values, ["Paper deadline is Jan 22, 2027"], PAGE)   # not on page
    assert not check_quotes(values, ["Abstract submission deadline: January 14, 2027"], PAGE)


# --- noise rules -----------------------------------------------------------------

def test_rules_drop_feed_direct_cycle_for_arr_venue():
    d = draft(field="new_cycle", slug="acl", entity="conference:7",
              new=json.dumps({"submission_deadline": "2027-01-04"}))
    keep = draft(field="new_cycle", slug="acl", entity="conference:7", sources=("arr-dates",),
                 new=json.dumps({"commitment_deadline": "2027-03-15"}))
    dropped = []
    kept, notes = apply_rules([d, keep], CONFS, dropped)
    assert kept == [keep] and "ARR" in notes[0] and dropped == [d]


def test_rules_flag_venue_as_city_and_disagreement():
    city = draft(field="city", new="Riocentro", entity="edition:4")
    a = draft(new="2027-01-22", entity="cycle:9")
    b = draft(new="2027-01-29", entity="cycle:9", sources=("ai-deadlines",))
    kept, _ = apply_rules([city, a, b], CONFS)
    assert any("venue building" in f for f in city.flags)
    assert a.flags and b.flags


# --- verdicts ----------------------------------------------------------------------

def test_model_confirmation_needs_real_quote():
    good = draft(new="2027-01-22")
    lying = draft(field="abstract_deadline", new="2027-01-10")
    client, calls = fake_client([
        {"id": 0, "verdict": "confirmed", "quotes": ["Full paper submission deadline: Jan 22, 2027."]},
        {"id": 1, "verdict": "confirmed", "quotes": ["Abstract submission deadline: January 14, 2027"]},
    ])
    v = verify_drafts(client, "m", [good, lying], CONFS, {"icml": [("https://icml", PAGE)]}, [])
    assert v[0].status == CONFIRMED
    assert v[1].status == NOT_FOUND          # quote is real but shows another date
    assert len(calls) == 1                   # one call per venue


def test_contradiction_and_missing_page():
    d = draft(new="2027-01-29")
    other = draft(slug="nopage")
    client, _ = fake_client([{"id": 0, "verdict": "contradicted",
                              "quotes": ["Full paper submission deadline: Jan 22, 2027."]}])
    v = verify_drafts(client, "m", [d, other], {**CONFS, "nopage": CONFS["icml"]},
                      {"icml": [("https://icml", PAGE)]}, [])
    assert v[0].status == CONTRADICTED and v[1].status == NO_PAGE


def test_trusted_and_official_evidence_skip_the_model():
    trusted = draft(field="new_stat", sources=("official:aclanthology",),
                    new=json.dumps({"accepted": 2704, "track": "main"}))
    official = draft(sources=("official:icml.cc",),
                     evidence="Full paper submission deadline: Jan 22, 2027.")
    v = verify_drafts(None, "m", [trusted, official], CONFS, {"icml": [("https://icml", PAGE)]}, [])
    assert v[0].status == TRUSTED and v[1].status == CONFIRMED


def test_failed_call_leaves_everything_for_review():
    def boom(**kw):
        raise RuntimeError("credit balance is too low")

    client = SimpleNamespace(messages=SimpleNamespace(create=boom))
    errors = []
    v = verify_drafts(client, "m", [draft()], CONFS, {"icml": [("https://icml", PAGE)]}, errors)
    assert v[0].status == NOT_FOUND and errors


# --- policy ------------------------------------------------------------------------

def test_policy_new_facts_auto_changes_wait():
    assert decide(draft(old=None), Verdict(CONFIRMED), True, False) == "auto"
    assert decide(draft(old="2027-01-15"), Verdict(CONFIRMED), True, False) == "review"
    assert decide(draft(old="2027-01-15"), Verdict(CONFIRMED), True, True) == "auto"
    assert decide(draft(old=None), Verdict(NOT_FOUND), True, True) == "review"
    flagged = draft(old=None)
    flagged.flags.append("x")
    assert decide(flagged, Verdict(CONFIRMED), True, True) == "review"
    assert decide(draft(old=None), Verdict(CONFIRMED), False, False) == "review"


def test_sec_deadlines_tolerates_tabs():
    text = "- name: CCS\n  year: 2027\n  deadline: ['2027-01-15 23:59']\n  place: \tDenver, CO, USA\n"
    facts = sec_deadlines.parse(text, {"CCS": "ccs"}, "https://feed", __import__("datetime").date(2026, 12, 9))
    assert facts and facts[0].slug == "ccs"


def test_rules_merge_same_new_cycle_from_two_feeds():
    full = draft(field="new_cycle", entity="conference:3",
                 new=json.dumps({"edition_id": 19, "abstract_deadline": "2027-01-11",
                                 "submission_deadline": "2027-01-15"}))
    thin = draft(field="new_cycle", entity="conference:3", sources=("sec-deadlines",),
                 new=json.dumps({"edition_id": 19, "submission_deadline": "2027-01-15"}))
    other = draft(field="new_cycle", entity="conference:3",
                  new=json.dumps({"edition_id": 19, "submission_deadline": "2027-04-19"}))
    kept, _ = apply_rules([full, thin, other], CONFS)
    assert len(kept) == 2
    assert json.loads(kept[0].new_value)["abstract_deadline"] == "2027-01-11"
    assert kept[0].sources == ["ccfddl", "sec-deadlines"] and not kept[0].flags
