"""Phase 4 units: validation gates, extraction->facts, page cache. LLM mocked."""
from datetime import date
from types import SimpleNamespace

from agent.extract import extract_page, facts_from_extraction
from agent.pages import PageState, html_to_text
from agent.validate import validate_extraction

TODAY = date(2026, 8, 22)
PAGE = """USENIX Security '27 Call for Papers.
Cycle 1: Paper submissions due Tuesday, August 25, 2026.
Abstract registration due August 18, 2026. Notification to authors: December 3, 2026.
The 36th USENIX Security Symposium will take place August 11-13, 2027 in Denver."""


def result(**cycle):
    evidence = cycle.pop("evidence", {})
    return {"edition_year": 2027,
            "cycles": [{"name": "Cycle 1", "evidence": evidence, **cycle}],
            "event_start": None, "event_end": None, "city": None, "country": None}


def test_validate_keeps_evidenced_dates():
    r = result(submission_deadline="2026-08-25",
               evidence={"submission_deadline": "Paper submissions due Tuesday, August 25, 2026"})
    cleaned, issues = validate_extraction(r, PAGE, TODAY, "USENIX")
    assert cleaned["cycles"][0]["submission_deadline"] == "2026-08-25"
    assert issues == []


def test_validate_drops_unevidenced_and_hallucinated():
    r = result(submission_deadline="2026-08-25",
               notification="2026-12-03",
               evidence={"submission_deadline": "this quote is not in the page",
                         "notification": "Notification to authors: December 3, 2026"})
    cleaned, issues = validate_extraction(r, PAGE, TODAY, "USENIX")
    assert cleaned["cycles"][0]["submission_deadline"] is None
    assert cleaned["cycles"][0]["notification"] == "2026-12-03"
    assert any("evidence quote not found" in i for i in issues)


def test_validate_ordering_and_year_gates():
    r = result(submission_deadline="2026-08-25", notification="2026-08-20",
               abstract_deadline="2031-01-01",
               evidence={"submission_deadline": "Paper submissions due Tuesday, August 25, 2026",
                         "notification": "Notification to authors: December 3, 2026",
                         "abstract_deadline": "Abstract registration due August 18, 2026"})
    cleaned, issues = validate_extraction(r, PAGE, TODAY, "USENIX")
    c = cleaned["cycles"][0]
    assert c["abstract_deadline"] is None          # implausible year
    assert c["notification"] is None               # not after submission
    assert c["submission_deadline"] == "2026-08-25"
    assert len(issues) == 2


def test_validate_drops_empty_cycles():
    r = result(submission_deadline="2026-08-25", evidence={})
    cleaned, _ = validate_extraction(r, PAGE, TODAY, "USENIX")
    assert cleaned["cycles"] == []  # only date lost its evidence -> cycle gone


def test_facts_from_extraction():
    r = result(submission_deadline="2026-08-25", abstract_deadline="2026-08-18",
               evidence={"submission_deadline": "Paper submissions due Tuesday, August 25, 2026",
                         "abstract_deadline": "Abstract registration due August 18, 2026"})
    r["event_start"] = "2027-08-11"
    r["city"] = "Denver"
    facts = facts_from_extraction(r, "usenix-security", 2027, "https://www.usenix.org/x")
    cycle = [f for f in facts if f.kind == "cycle"][0]
    assert cycle.source == "official:www.usenix.org"
    assert cycle.year == 2027
    assert cycle.data["submission_deadline"] == date(2026, 8, 25)
    assert cycle.data["evidence"]["abstract_deadline"].startswith("Abstract registration")
    edition = [f for f in facts if f.kind == "edition"][0]
    assert edition.data["city"] == "Denver"


def test_extract_page_with_fake_client():
    payload = {"edition_year": 2027, "cycles": []}
    fake = SimpleNamespace(messages=SimpleNamespace(create=lambda **kw: SimpleNamespace(
        content=[SimpleNamespace(type="tool_use", input=payload)]
    )))
    assert extract_page(fake, "USENIX", 2027, PAGE) == payload


def test_page_state_cache(tmp_path):
    state = PageState(tmp_path / "state.json")
    assert state.changed("https://x", "hello") is True
    state.save()
    assert PageState(tmp_path / "state.json").changed("https://x", "hello") is True  # not marked yet
    state.mark("https://x", "hello")
    state.save()
    state2 = PageState(tmp_path / "state.json")
    assert state2.changed("https://x", "hello") is False
    assert state2.changed("https://x", "hello CHANGED") is True


def test_html_to_text_strips_markup():
    text = html_to_text("<html><script>evil()</script><body><h1>CFP</h1><p>Due Aug 25, 2026</p></body></html>")
    assert "CFP" in text and "Due Aug 25, 2026" in text and "evil" not in text


def test_validate_drops_side_tracks_keeps_main():
    from agent.validate import is_minor_track
    assert is_minor_track("Short Papers", "Short Papers")
    assert is_minor_track("Industry Innovation Forum", None)
    assert is_minor_track("PhD Symposium", "PhD Symposium")
    assert is_minor_track("Full Submission", "Web4All")
    assert not is_minor_track("Research & Industry track", "Research & Industry Track Papers")
    assert not is_minor_track("Cycle 2", "Important Dates")
    assert not is_minor_track("PoPETs Issue 3", None)
    r = {"edition_year": 2027, "cycles": [
        {"name": "Short papers", "section": "Short Papers",
         "submission_deadline": "2026-08-25",
         "evidence": {"submission_deadline": "Paper submissions due Tuesday, August 25, 2026"}}]}
    cleaned, issues = validate_extraction(r, PAGE, TODAY, "USENIX")
    assert cleaned["cycles"] == [] and "not the main paper track" in issues[0]
