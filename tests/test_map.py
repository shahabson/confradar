"""Tests for the /map page and the home submissions column."""
from datetime import date, timedelta

from tests.test_api import client  # noqa: F401  (shared seeded-client fixture)

from app import viz


def test_map_page_renders(client):
    r = client.get("/map")
    assert r.status_code == 200
    assert r.text.count('viewBox="0 0 1340 620"') == 1  # the selectivity chart
    # bubbles link to venue pages
    assert 'href="/conference/neurips"' in r.text
    assert 'href="/conference/iclr"' in r.text
    # SaTML has no published rate → named in the not-plotted note, never invented
    assert "SaTML" in r.text
    assert 'href="/conference/satml"' in r.text


def test_map_nav_link(client):
    assert 'href="/map"' in client.get("/").text


def test_home_submissions_column(client):
    html = client.get("/").text
    assert "Subm." in html
    # a known venue's submission count appears with thousands separator
    assert "21,575" in html or "23,918" in html or "12,145" in html


def test_home_sortable_headers(client):
    html = client.get("/").text
    for key in ("name", "field", "deadline", "event", "rank", "rate", "subs"):
        assert f'data-sort="{key}"' in html, f"missing sort button {key}"
    # rows carry the values the client-side sort reads
    for attr in ('data-name="', 'data-event="', 'data-rate="', 'data-subs="'):
        assert attr in html


def test_static_assets_cache_busted(client):
    """CSS/JS URLs carry a content hash so browsers can't serve stale copies."""
    import re

    html = client.get("/").text
    m = re.search(r'/static/styles\.css\?v=([0-9a-f]{8})', html)
    assert m, "styles.css not cache-busted"
    assert f'/static/app.js?v={m.group(1)}' in html


def test_accepted_only_stats_render_on_edition_table(client):
    """SaTML publishes accepted counts but no submissions — show the count,
    never a rate."""
    page = client.get("/conference/satml").text
    assert "62 papers" in page  # SaTML 2026 accepted count
    assert "papers</span>" in page


def test_collect_shapes(client):
    from app.db import get_session
    from app.main import app
    from app.queries import load_conferences

    session = next(app.dependency_overrides[get_session]())
    today = date(2026, 8, 27)
    venues = viz.collect(load_conferences(session), today)
    slugs = {v["slug"] for v in venues}
    # journals/platforms have no yearly edition → excluded
    assert "tacl" not in slugs and "arr" not in slugs
    assert "neurips" in slugs and "satml" in slugs
    # SaTML: accepted counts exist but no denominator → no rate
    satml = next(v for v in venues if v["slug"] == "satml")
    assert satml["rate"] is None
    # every venue (dated or customary-month) lands in the coming year, not the past
    for v in venues:
        assert v["date"] >= today - timedelta(days=1), v["slug"]
        assert v["date"] <= today + timedelta(days=400), v["slug"]
