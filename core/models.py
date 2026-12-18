"""Database tables.

Week 1 tables from the plan: goals, tasks, notes, posts, leads, interview_log.
Plus agent_runs and tool_calls, so every tool call is logged with its input,
output and the run's cost (the plan's safety rule).
"""

from datetime import date, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    ForeignKey,
    Integer,
    Numeric,
    SmallInteger,
    String,
    Text,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column, relationship

from core.db import Base

# Allowed values, kept in one place so tools and checks agree.
TRACKS = ("job", "sribuilds", "jyutrix", "sector", "clinic", "personal")
GOAL_STATUSES = ("active", "done", "dropped")
TASK_STATUSES = ("todo", "doing", "blocked", "done")
NOTE_KINDS = ("update", "idea", "journal")
POST_STATUSES = ("draft", "approved", "posted", "rejected")
POST_FORMATS = ("carousel", "reel", "caption", "story")
LEAD_ORG_TYPES = ("clinic", "ngo", "other")
LEAD_STATUSES = ("new", "contacted", "replied", "won", "lost")
RUN_STATUSES = ("running", "done", "error")


def _in(column: str, values: tuple[str, ...]) -> str:
    quoted = ", ".join(f"'{v}'" for v in values)
    return f"{column} IN ({quoted})"


class TimestampMixin:
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )


class Goal(TimestampMixin, Base):
    __tablename__ = "goals"
    __table_args__ = (
        CheckConstraint(_in("track", TRACKS), name="goals_track_valid"),
        CheckConstraint(_in("status", GOAL_STATUSES), name="goals_status_valid"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    track: Mapped[str] = mapped_column(String(32), nullable=False)
    title: Mapped[str] = mapped_column(String(300), nullable=False)
    description: Mapped[str | None] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(16), nullable=False, server_default="active")
    target_date: Mapped[date | None] = mapped_column(Date)

    tasks: Mapped[list["Task"]] = relationship(back_populates="goal")


class Task(TimestampMixin, Base):
    __tablename__ = "tasks"
    __table_args__ = (
        CheckConstraint(_in("track", TRACKS), name="tasks_track_valid"),
        CheckConstraint(_in("status", TASK_STATUSES), name="tasks_status_valid"),
        CheckConstraint("priority BETWEEN 1 AND 3", name="tasks_priority_range"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    title: Mapped[str] = mapped_column(String(300), nullable=False)
    track: Mapped[str] = mapped_column(String(32), nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False, server_default="todo")
    # 1 = high, 2 = normal, 3 = low
    priority: Mapped[int] = mapped_column(SmallInteger, nullable=False, server_default="2")
    due_date: Mapped[date | None] = mapped_column(Date, index=True)
    notes: Mapped[str | None] = mapped_column(Text)
    goal_id: Mapped[int | None] = mapped_column(ForeignKey("goals.id", ondelete="SET NULL"), index=True)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    goal: Mapped[Goal | None] = relationship(back_populates="tasks")


class Note(Base):
    """Build notes and other notes; /update notes feed the content agent."""

    __tablename__ = "notes"
    __table_args__ = (
        CheckConstraint(_in("kind", NOTE_KINDS), name="notes_kind_valid"),
        CheckConstraint(f"track IS NULL OR {_in('track', TRACKS)}", name="notes_track_valid"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    kind: Mapped[str] = mapped_column(String(16), nullable=False, server_default="update")
    track: Mapped[str | None] = mapped_column(String(32))
    body: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False, index=True
    )


class Post(TimestampMixin, Base):
    """Sribuilds drafts. Agents only ever write drafts; posting is the owner's step."""

    __tablename__ = "posts"
    __table_args__ = (
        CheckConstraint(_in("status", POST_STATUSES), name="posts_status_valid"),
        CheckConstraint(_in("format", POST_FORMATS), name="posts_format_valid"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    platform: Mapped[str] = mapped_column(String(32), nullable=False, server_default="instagram")
    format: Mapped[str] = mapped_column(String(16), nullable=False)
    title: Mapped[str | None] = mapped_column(String(300))
    body: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False, server_default="draft")
    source_note_id: Mapped[int | None] = mapped_column(ForeignKey("notes.id", ondelete="SET NULL"))
    posted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class Lead(TimestampMixin, Base):
    """Jyutrix outreach leads (clinics and NGOs)."""

    __tablename__ = "leads"
    __table_args__ = (
        CheckConstraint(_in("org_type", LEAD_ORG_TYPES), name="leads_org_type_valid"),
        CheckConstraint(_in("status", LEAD_STATUSES), name="leads_status_valid"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    name: Mapped[str] = mapped_column(String(300), nullable=False)
    org_type: Mapped[str] = mapped_column(String(16), nullable=False)
    contact_name: Mapped[str | None] = mapped_column(String(200))
    phone: Mapped[str | None] = mapped_column(String(32))
    email: Mapped[str | None] = mapped_column(String(320))
    city: Mapped[str | None] = mapped_column(String(100))
    status: Mapped[str] = mapped_column(String(16), nullable=False, server_default="new")
    next_followup_date: Mapped[date | None] = mapped_column(Date, index=True)
    notes: Mapped[str | None] = mapped_column(Text)


class InterviewLog(Base):
    __tablename__ = "interview_log"
    __table_args__ = (
        CheckConstraint("score IS NULL OR score BETWEEN 0 AND 10", name="interview_log_score_range"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    topic: Mapped[str] = mapped_column(String(100), nullable=False, index=True)
    question: Mapped[str] = mapped_column(Text, nullable=False)
    answer: Mapped[str | None] = mapped_column(Text)
    score: Mapped[int | None] = mapped_column(SmallInteger)
    feedback: Mapped[str | None] = mapped_column(Text)
    asked_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    answered_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class AgentRun(Base):
    """One call to Agent.run: tokens, cost and outcome."""

    __tablename__ = "agent_runs"
    __table_args__ = (CheckConstraint(_in("status", RUN_STATUSES), name="agent_runs_status_valid"),)

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    agent_name: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    model: Mapped[str] = mapped_column(String(64), nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False, server_default="running")
    input_text: Mapped[str] = mapped_column(Text, nullable=False)
    output_text: Mapped[str | None] = mapped_column(Text)
    stop_reason: Mapped[str | None] = mapped_column(String(32))
    turns: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    input_tokens: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    output_tokens: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    cache_read_tokens: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    cache_write_tokens: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    cost_usd: Mapped[Decimal | None] = mapped_column(Numeric(12, 6))
    error: Mapped[str | None] = mapped_column(Text)
    started_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False, index=True
    )
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    tool_calls: Mapped[list["ToolCall"]] = relationship(back_populates="run", order_by="ToolCall.id")


class ToolCall(Base):
    __tablename__ = "tool_calls"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    run_id: Mapped[int] = mapped_column(
        ForeignKey("agent_runs.id", ondelete="CASCADE"), nullable=False, index=True
    )
    turn: Mapped[int] = mapped_column(Integer, nullable=False)
    tool_name: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    input: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    output: Mapped[str] = mapped_column(Text, nullable=False)
    is_error: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default="false")
    duration_ms: Mapped[int] = mapped_column(Integer, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )

    run: Mapped[AgentRun] = relationship(back_populates="tool_calls")
