"""Task tools: the first tools on the registry, and the hero's to-do list."""

from __future__ import annotations

from datetime import date

from sqlalchemy import case, select

from core.models import TASK_STATUSES, TRACKS, Task
from core.tool_library import registry
from core.tools import ToolContext


def _session(ctx: ToolContext):
    if ctx.session is None:
        raise RuntimeError("This tool needs a database session.")
    return ctx.session


def _task_dict(task: Task) -> dict:
    return {
        "id": task.id,
        "title": task.title,
        "track": task.track,
        "status": task.status,
        "priority": task.priority,
        "due_date": task.due_date.isoformat() if task.due_date else None,
        "notes": task.notes,
    }


@registry.register(
    description=(
        "Add a task to Srikanth's task list. Use it when he asks to remember or plan something. "
        "Returns the saved task with its id."
    ),
    input_schema={
        "type": "object",
        "properties": {
            "title": {"type": "string", "minLength": 1, "maxLength": 300, "description": "What to do."},
            "track": {"type": "string", "enum": list(TRACKS), "description": "Which part of his life or work."},
            "priority": {"type": "integer", "minimum": 1, "maximum": 3, "description": "1 high, 2 normal, 3 low."},
            "due_date": {"type": "string", "format": "date", "description": "YYYY-MM-DD, if there is a deadline."},
            "notes": {"type": "string", "maxLength": 2000},
        },
        "required": ["title", "track"],
        "additionalProperties": False,
    },
)
async def add_task(
    ctx: ToolContext,
    title: str,
    track: str,
    priority: int = 2,
    due_date: str | None = None,
    notes: str | None = None,
) -> dict:
    session = _session(ctx)
    task = Task(
        title=title.strip(),
        track=track,
        priority=priority,
        due_date=date.fromisoformat(due_date) if due_date else None,
        notes=notes,
    )
    session.add(task)
    await session.flush()
    await session.refresh(task)
    return _task_dict(task)


@registry.register(
    description=(
        "List Srikanth's open tasks (not done), most urgent first: high priority, then nearest due date. "
        "Filter by track or status if asked."
    ),
    input_schema={
        "type": "object",
        "properties": {
            "track": {"type": "string", "enum": list(TRACKS)},
            "status": {"type": "string", "enum": list(TASK_STATUSES)},
            "due_by": {"type": "string", "format": "date", "description": "Only tasks due on or before this date."},
            "limit": {"type": "integer", "minimum": 1, "maximum": 100},
        },
        "additionalProperties": False,
    },
)
async def list_tasks(
    ctx: ToolContext,
    track: str | None = None,
    status: str | None = None,
    due_by: str | None = None,
    limit: int = 20,
) -> dict:
    session = _session(ctx)
    query = select(Task)
    if status:
        query = query.where(Task.status == status)
    else:
        query = query.where(Task.status != "done")
    if track:
        query = query.where(Task.track == track)
    if due_by:
        query = query.where(Task.due_date <= date.fromisoformat(due_by))
    query = query.order_by(
        Task.priority,
        case((Task.due_date.is_(None), 1), else_=0),
        Task.due_date,
        Task.id,
    ).limit(limit)
    tasks = (await session.scalars(query)).all()
    return {"count": len(tasks), "tasks": [_task_dict(t) for t in tasks]}
