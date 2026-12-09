"""Next-deadline computation over CFP cycles."""
from __future__ import annotations

from datetime import date

from app.models import CfpCycle, Conference

# (field, human label) in the order they occur within a cycle
MILESTONES: list[tuple[str, str]] = [
    ("abstract_deadline", "Abstract"),
    ("submission_deadline", "Submission"),
    ("commitment_deadline", "Commitment"),
    ("notification", "Notification"),
    ("camera_ready", "Camera-ready"),
]

# Which milestones count as an action a *submitting author* must take.
AUTHOR_ACTION_FIELDS = {"abstract_deadline", "submission_deadline", "commitment_deadline"}
# On a review platform (ARR) the author's only action is to submit: the
# commitment date belongs to each venue (NAACL, ACL, ...), which shows it.
PLATFORM_ACTION_FIELDS = {"abstract_deadline", "submission_deadline"}


def _action_fields(conference: Conference) -> set[str]:
    return PLATFORM_ACTION_FIELDS if conference.kind == "platform" else AUTHOR_ACTION_FIELDS


def cycle_milestones(cycle: CfpCycle, today: date, author_actions_only: bool = False,
                     action_fields: set[str] = AUTHOR_ACTION_FIELDS):
    """Yield (date, field, label) for future milestones of one cycle, soonest first."""
    out = []
    for field, label in MILESTONES:
        if author_actions_only and field not in action_fields:
            continue
        value = getattr(cycle, field)
        if value is not None and value >= today:
            out.append((value, field, label))
    out.sort(key=lambda t: t[0])
    return out


def next_deadline(conference: Conference, today: date) -> dict | None:
    """The soonest future author-action milestone across all of a conference's cycles."""
    best: dict | None = None
    fields = _action_fields(conference)
    for cycle in conference.cycles:
        for value, field, label in cycle_milestones(cycle, today, author_actions_only=True,
                                                    action_fields=fields):
            if best is None or value < best["date"]:
                best = {
                    "date": value,
                    "kind": label,
                    "cycle": cycle.name,
                    "cycle_id": cycle.id,
                    "tz": cycle.tz_label,
                    "cfp_url": cycle.cfp_url,
                }
            break  # only the first future milestone of each cycle matters
    return best


def upcoming_deadlines(conferences: list[Conference], today: date, within_days: int | None = None):
    """Flattened future author-action milestones across venues, soonest first."""
    rows = []
    for conf in conferences:
        fields = _action_fields(conf)
        for cycle in conf.cycles:
            for value, field, label in cycle_milestones(cycle, today, author_actions_only=True,
                                                        action_fields=fields):
                if within_days is not None and (value - today).days > within_days:
                    continue
                rows.append(
                    {
                        "conference": conf.slug,
                        "acronym": conf.acronym,
                        "date": value,
                        "days_left": (value - today).days,
                        "kind": label,
                        "cycle": cycle.name,
                        "tz": cycle.tz_label,
                        "cfp_url": cycle.cfp_url,
                        "source_url": cycle.source_url,
                        "last_verified": cycle.last_verified,
                    }
                )
    rows.sort(key=lambda r: r["date"])
    return rows
