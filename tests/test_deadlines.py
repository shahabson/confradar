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


def test_platform_next_deadline_is_the_next_submission_not_a_commitment():
    from app.models import CfpCycle, Conference
    arr = Conference(slug="arr", acronym="ARR", name="ACL Rolling Review", kind="platform")
    arr.cycles = [
        CfpCycle(name="October 2026 cycle", submission_deadline=date(2026, 10, 12),
                 notification=date(2026, 12, 17), commitment_deadline=date(2026, 12, 23)),
        CfpCycle(name="January 2027 cycle", submission_deadline=date(2027, 1, 4),
                 commitment_deadline=date(2027, 3, 15)),
    ]
    nd = next_deadline(arr, date(2026, 12, 9))
    assert nd["cycle"] == "January 2027 cycle" and nd["kind"] == "Submission"
    arr.kind = "conference"
    assert next_deadline(arr, date(2026, 12, 9))["kind"] == "Commitment"
