"""SQLAlchemy 2.0 models — the data model from action-plan.md §3.

Conventions:
- Every date-bearing row carries source_url + last_verified where it matters.
- CfpCycle.conference_id is always set; edition_id is NULL for platform-level
  cycles (ARR review cycles, TACL rolling submission) that don't belong to a
  single edition.
- "kind" distinguishes normal conferences from review platforms (ARR) and
  journal-style venues (TACL).
"""
from __future__ import annotations

from datetime import date, datetime, timezone

from sqlalchemy import (
    JSON,
    Boolean,
    Date,
    DateTime,
    Float,
    ForeignKey,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


class Base(DeclarativeBase):
    pass


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


class Conference(Base):
    __tablename__ = "conference"

    id: Mapped[int] = mapped_column(primary_key=True)
    slug: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    acronym: Mapped[str] = mapped_column(String(64))
    name: Mapped[str] = mapped_column(String(255))
    kind: Mapped[str] = mapped_column(String(16), default="conference")  # conference|platform|journal
    field_tags: Mapped[list] = mapped_column(JSON, default=list)  # NLP|ML|AI|IR|DM|SEC
    organizer: Mapped[str | None] = mapped_column(String(255))
    series_url: Mapped[str | None] = mapped_column(String(512))
    uses_arr: Mapped[bool] = mapped_column(Boolean, default=False)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    notes: Mapped[str | None] = mapped_column(Text)
    sources: Mapped[list] = mapped_column(JSON, default=list)

    editions: Mapped[list[Edition]] = relationship(
        back_populates="conference", cascade="all, delete-orphan", order_by="Edition.year.desc()"
    )
    rankings: Mapped[list[RankingSnapshot]] = relationship(
        back_populates="conference", cascade="all, delete-orphan"
    )
    cycles: Mapped[list[CfpCycle]] = relationship(
        back_populates="conference", cascade="all, delete-orphan"
    )


class RankingSnapshot(Base):
    __tablename__ = "ranking_snapshot"
    __table_args__ = (UniqueConstraint("conference_id", "system", "system_edition"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    conference_id: Mapped[int] = mapped_column(ForeignKey("conference.id"), index=True)
    system: Mapped[str] = mapped_column(String(16))  # CORE|CCF|GS_H5
    value: Mapped[str] = mapped_column(String(32))  # "A*", "A", "142"
    system_edition: Mapped[str | None] = mapped_column(String(128))  # e.g. "ICORE 2026"
    retrieved_at: Mapped[date | None] = mapped_column(Date)
    source_url: Mapped[str | None] = mapped_column(String(512))

    conference: Mapped[Conference] = relationship(back_populates="rankings")


class Edition(Base):
    __tablename__ = "edition"
    __table_args__ = (UniqueConstraint("conference_id", "label"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    conference_id: Mapped[int] = mapped_column(ForeignKey("conference.id"), index=True)
    label: Mapped[str] = mapped_column(String(128))  # "ACL 2027"
    year: Mapped[int] = mapped_column(Integer, index=True)
    city: Mapped[str | None] = mapped_column(String(128))
    country: Mapped[str | None] = mapped_column(String(128))
    start_date: Mapped[date | None] = mapped_column(Date)
    end_date: Mapped[date | None] = mapped_column(Date)
    website_url: Mapped[str | None] = mapped_column(String(512))
    status: Mapped[str] = mapped_column(String(16), default="announced")  # announced|upcoming|completed
    proceedings_venue: Mapped[str | None] = mapped_column(String(128))
    proceedings_url: Mapped[str | None] = mapped_column(String(512))
    proceedings_published_on: Mapped[date | None] = mapped_column(Date)

    conference: Mapped[Conference] = relationship(back_populates="editions")
    cycles: Mapped[list[CfpCycle]] = relationship(
        back_populates="edition", cascade="all, delete-orphan"
    )
    acceptance_stats: Mapped[list[AcceptanceStat]] = relationship(
        back_populates="edition", cascade="all, delete-orphan"
    )


class CfpCycle(Base):
    __tablename__ = "cfp_cycle"

    id: Mapped[int] = mapped_column(primary_key=True)
    conference_id: Mapped[int] = mapped_column(ForeignKey("conference.id"), index=True)
    edition_id: Mapped[int | None] = mapped_column(ForeignKey("edition.id"), index=True)
    name: Mapped[str] = mapped_column(String(160))
    cycle_type: Mapped[str] = mapped_column(String(24), default="direct")  # direct|arr_commitment|journal_rolling
    abstract_deadline: Mapped[date | None] = mapped_column(Date)
    submission_deadline: Mapped[date | None] = mapped_column(Date)
    notification: Mapped[date | None] = mapped_column(Date)
    camera_ready: Mapped[date | None] = mapped_column(Date)
    commitment_deadline: Mapped[date | None] = mapped_column(Date)
    tz_label: Mapped[str] = mapped_column(String(32), default="AoE")
    cfp_url: Mapped[str | None] = mapped_column(String(512))
    status: Mapped[str] = mapped_column(String(16), default="announced")  # announced|open|closed|decided
    source_url: Mapped[str | None] = mapped_column(String(512))
    last_verified: Mapped[date | None] = mapped_column(Date)

    conference: Mapped[Conference] = relationship(back_populates="cycles")
    edition: Mapped[Edition | None] = relationship(back_populates="cycles")


class AcceptanceStat(Base):
    __tablename__ = "acceptance_stat"
    __table_args__ = (UniqueConstraint("edition_id", "track"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    edition_id: Mapped[int] = mapped_column(ForeignKey("edition.id"), index=True)
    track: Mapped[str] = mapped_column(String(48), default="main")
    submissions: Mapped[int | None] = mapped_column(Integer)
    accepted: Mapped[int | None] = mapped_column(Integer)
    rate: Mapped[float | None] = mapped_column(Float)  # accepted / submissions, computed at load
    source_url: Mapped[str | None] = mapped_column(String(512))
    note: Mapped[str | None] = mapped_column(Text)

    edition: Mapped[Edition] = relationship(back_populates="acceptance_stats")


class AgentRun(Base):
    __tablename__ = "agent_run"

    id: Mapped[int] = mapped_column(primary_key=True)
    started_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime)
    status: Mapped[str] = mapped_column(String(16), default="running")  # running|ok|failed
    pages_fetched: Mapped[int] = mapped_column(Integer, default=0)
    pages_changed: Mapped[int] = mapped_column(Integer, default=0)
    proposals_created: Mapped[int] = mapped_column(Integer, default=0)
    report_path: Mapped[str | None] = mapped_column(String(512))


class Proposal(Base):
    __tablename__ = "proposal"

    id: Mapped[int] = mapped_column(primary_key=True)
    run_id: Mapped[int | None] = mapped_column(ForeignKey("agent_run.id"), index=True)
    entity_ref: Mapped[str] = mapped_column(String(255))  # e.g. "cfp_cycle:42"
    field: Mapped[str] = mapped_column(String(64))
    old_value: Mapped[str | None] = mapped_column(Text)
    new_value: Mapped[str | None] = mapped_column(Text)
    confidence: Mapped[float | None] = mapped_column(Float)
    evidence_quote: Mapped[str | None] = mapped_column(Text)
    source_url: Mapped[str | None] = mapped_column(String(512))
    status: Mapped[str] = mapped_column(String(16), default="pending")  # pending|approved|rejected|auto_applied
    decided_at: Mapped[datetime | None] = mapped_column(DateTime)


class ChangeLog(Base):
    __tablename__ = "change_log"

    id: Mapped[int] = mapped_column(primary_key=True)
    entity_ref: Mapped[str] = mapped_column(String(255))
    field: Mapped[str] = mapped_column(String(64))
    old_value: Mapped[str | None] = mapped_column(Text)
    new_value: Mapped[str | None] = mapped_column(Text)
    source_url: Mapped[str | None] = mapped_column(String(512))
    applied_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    applied_by: Mapped[str] = mapped_column(String(32), default="agent")  # agent|ahmad
