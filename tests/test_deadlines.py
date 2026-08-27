from datetime import date

from app.deadlines import cycle_milestones, next_deadline
from app.models import CfpCycle, Conference


def make_cycle(**kw) -> CfpCycle:
    defaults = dict(name="Main track", cycle_type="direct", tz_label="AoE", status="open")
    defaults.update(kw)
    return CfpCycle(**defaults)


def test_cycle_milestones_orders_future_only():
    c = make_cycle(
        abstract_deadline=date(2026, 9, 1),
        submission_deadline=date(2026, 9, 8),
        notification=date(2026, 12, 1),
    )
    today = date(2026, 9, 5)  # abstract already past
    ms = cycle_milestones(c, today)
    assert [m[1] for m in ms] == ["submission_deadline", "notification"]
    assert ms[0][0] == date(2026, 9, 8)


def test_next_deadline_prefers_author_actions_and_soonest_cycle():
    conf = Conference(slug="x", acronym="X", name="X Conf")
    c1 = make_cycle(notification=date(2026, 9, 1))  # not an author action
    c2 = make_cycle(name="Cycle 2", submission_deadline=date(2026, 11, 17))
    conf.cycles = [c1, c2]
    nd = next_deadline(conf, date(2026, 8, 22))
    assert nd is not None
    assert nd["kind"] == "Submission"
    assert nd["date"] == date(2026, 11, 17)
    assert nd["cycle"] == "Cycle 2"


def test_next_deadline_none_when_everything_past():
    conf = Conference(slug="x", acronym="X", name="X Conf")
    conf.cycles = [make_cycle(submission_deadline=date(2026, 1, 1))]
    assert next_deadline(conf, date(2026, 8, 22)) is None
