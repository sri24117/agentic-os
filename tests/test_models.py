import pytest
from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext
from sqlalchemy import inspect
from sqlalchemy.exc import IntegrityError

from core.db import Base
from core.models import Goal, InterviewLog, Lead, Note, Post, Task

WEEK1_TABLES = {"goals", "tasks", "notes", "posts", "leads", "interview_log", "agent_runs", "tool_calls"}


async def test_migration_creates_every_table(db) -> None:
    conn = await db.connection()
    names = await conn.run_sync(lambda c: set(inspect(c).get_table_names()))
    assert WEEK1_TABLES <= names


async def test_migrations_match_the_models(db) -> None:
    """Fails if someone edits core/models.py without adding a migration."""
    conn = await db.connection()

    def diff(sync_conn):
        ctx = MigrationContext.configure(sync_conn, opts={"compare_type": True})
        return compare_metadata(ctx, Base.metadata)

    assert await conn.run_sync(diff) == []


async def test_rows_round_trip_with_defaults(db) -> None:
    goal = Goal(track="job", title="Switch to a Python backend + AI role")
    db.add(goal)
    await db.flush()
    db.add_all(
        [
            Task(title="Build agentic-os week 1", track="job", goal_id=goal.id),
            Note(body="Shipped the tool registry today", track="sribuilds"),
            Post(format="carousel", body="5 things I learned building an agent loop"),
            Lead(name="Sunrise Clinic", org_type="clinic", city="Hyderabad"),
            InterviewLog(topic="fastapi", question="How does dependency injection work in FastAPI?"),
        ]
    )
    await db.commit()

    task = (await db.execute(Task.__table__.select())).one()
    assert task.status == "todo" and task.priority == 2 and task.created_at is not None
    assert (await db.get(Goal, goal.id)).status == "active"
    post = (await db.execute(Post.__table__.select())).one()
    assert (post.status, post.platform) == ("draft", "instagram")


@pytest.mark.parametrize(
    "row",
    [
        lambda: Task(title="x", track="not-a-track"),
        lambda: Task(title="x", track="job", status="maybe"),
        lambda: Task(title="x", track="job", priority=7),
        lambda: Lead(name="x", org_type="bank"),
        lambda: Post(format="tweet", body="x"),
        lambda: InterviewLog(topic="x", question="q", score=11),
    ],
)
async def test_check_constraints_reject_bad_values(db, row) -> None:
    db.add(row())
    with pytest.raises(IntegrityError):
        await db.flush()
    await db.rollback()
