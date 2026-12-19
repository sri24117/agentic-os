"""FastAPI app: health check, the tool list, and a way to run an agent over HTTP.

Week 2 puts the Telegram bot and the scheduler in front of the same core.
"""

from __future__ import annotations

import hmac
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from decimal import Decimal
from typing import Annotated, Any

from datetime import date, datetime
from pathlib import Path

from fastapi import Depends, FastAPI, HTTPException, Query, Request, status
from fastapi.responses import FileResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from core.agent import Agent, AgentError
from core.config import Settings, get_settings
from core.db import make_engine, make_session_factory
from core.models import TASK_STATUSES, TRACKS, AgentRun, Task
from core.recorder import DbRecorder
from core.tool_library import registry
from core.tools import ToolContext


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    settings = get_settings()
    engine = make_engine(settings.database_url)
    app.state.engine = engine
    app.state.session_factory = make_session_factory(engine)
    app.state.llm_client = None  # created on first use, so the app starts without a key
    try:
        yield
    finally:
        await engine.dispose()


app = FastAPI(title="Agentic OS", version="0.1.0", lifespan=lifespan)
bearer = HTTPBearer(auto_error=False)


# --- dependencies -------------------------------------------------------------


def settings_dep() -> Settings:
    return get_settings()


async def session_dep(request: Request) -> AsyncIterator[AsyncSession]:
    async with request.app.state.session_factory() as session:
        try:
            yield session
            await session.commit()
        except Exception:
            await session.rollback()
            raise


def llm_client_dep(request: Request) -> Any:
    if request.app.state.llm_client is None:
        from anthropic import AsyncAnthropic

        request.app.state.llm_client = AsyncAnthropic()
    return request.app.state.llm_client


def require_token(
    settings: Annotated[Settings, Depends(settings_dep)],
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)],
) -> None:
    if not settings.app_api_token:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "Set APP_API_TOKEN to enable this endpoint.")
    if credentials is None or not hmac.compare_digest(
        credentials.credentials.encode(), settings.app_api_token.encode()
    ):
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Missing or wrong token.")


# --- schemas ------------------------------------------------------------------


class RunRequest(BaseModel):
    message: str = Field(min_length=1, max_length=20_000)
    agent_name: str = Field(default="core", pattern=r"^[a-z0-9_]{1,64}$")
    system_prompt: str | None = Field(default=None, max_length=50_000)
    tools: list[str] | None = Field(default=None, description="Tool names; default is every registered tool.")


class ToolCallOut(BaseModel):
    turn: int
    name: str
    input: Any
    output: str
    is_error: bool
    duration_ms: int


class RunResponse(BaseModel):
    run_id: int | None
    text: str
    stop_reason: str
    turns: int
    model: str
    input_tokens: int
    output_tokens: int
    cost_usd: Decimal | None
    tool_calls: list[ToolCallOut]


class TaskOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    title: str
    track: str
    status: str
    priority: int
    due_date: date | None
    notes: str | None


class ToolCallLogOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    turn: int
    tool_name: str
    input: Any
    output: str
    is_error: bool
    duration_ms: int


class RunOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    agent_name: str
    model: str
    status: str
    input_text: str
    output_text: str | None
    stop_reason: str | None
    turns: int
    input_tokens: int
    output_tokens: int
    cost_usd: Decimal | None
    started_at: datetime
    finished_at: datetime | None


class RunDetailOut(RunOut):
    error: str | None
    tool_calls: list[ToolCallLogOut]


class ToolOut(BaseModel):
    name: str
    description: str
    requires_approval: bool
    input_schema: dict[str, Any]


# --- routes -------------------------------------------------------------------

STATIC_DIR = Path(__file__).parent / "static"


@app.get("/", include_in_schema=False)
async def ui() -> FileResponse:
    """The web UI. It asks for APP_API_TOKEN in the page and calls the API below."""
    return FileResponse(STATIC_DIR / "index.html")



@app.get("/health")
async def health(request: Request) -> dict[str, str]:
    try:
        async with request.app.state.engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, f"database unavailable: {type(exc).__name__}") from exc
    return {"status": "ok", "database": "ok"}


@app.get("/tools", response_model=list[ToolOut], dependencies=[Depends(require_token)])
async def list_tools() -> list[ToolOut]:
    return [
        ToolOut(
            name=t.name,
            description=t.description,
            requires_approval=t.requires_approval,
            input_schema=t.input_schema,
        )
        for t in registry.tools()
    ]


@app.post("/agent/run", response_model=RunResponse, dependencies=[Depends(require_token)])
async def run_agent(
    body: RunRequest,
    request: Request,
    session: Annotated[AsyncSession, Depends(session_dep)],
    settings: Annotated[Settings, Depends(settings_dep)],
    client: Annotated[Any, Depends(llm_client_dep)],
) -> RunResponse:
    tool_names = body.tools if body.tools is not None else registry.names()
    unknown = [n for n in tool_names if n not in registry]
    if unknown:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, f"Unknown tools: {', '.join(unknown)}")

    kwargs: dict[str, Any] = {}
    if body.system_prompt:
        kwargs["system_prompt"] = body.system_prompt
    agent = Agent(
        name=body.agent_name,
        registry=registry,
        tool_names=tool_names,
        client=client,
        settings=settings,
        recorder=DbRecorder(request.app.state.session_factory),
        **kwargs,
    )
    try:
        result = await agent.run(body.message, ctx=ToolContext(session=session))
    except AgentError as exc:
        raise HTTPException(status.HTTP_502_BAD_GATEWAY, str(exc)) from exc

    return RunResponse(
        run_id=result.run_id,
        text=result.text,
        stop_reason=result.stop_reason,
        turns=result.turns,
        model=result.model,
        input_tokens=result.usage.input_tokens,
        output_tokens=result.usage.output_tokens,
        cost_usd=result.usage.cost_usd,
        tool_calls=[ToolCallOut(**vars(c)) for c in result.tool_calls],
    )


@app.get("/tasks", response_model=list[TaskOut], dependencies=[Depends(require_token)])
async def list_tasks_route(
    session: Annotated[AsyncSession, Depends(session_dep)],
    status_: Annotated[str | None, Query(alias="status")] = None,
    track: str | None = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
) -> list[Task]:
    if status_ is not None and status_ not in TASK_STATUSES:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, f"status must be one of {TASK_STATUSES}")
    if track is not None and track not in TRACKS:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, f"track must be one of {TRACKS}")
    query = select(Task)
    query = query.where(Task.status == status_) if status_ else query.where(Task.status != "done")
    if track:
        query = query.where(Task.track == track)
    query = query.order_by(Task.priority, Task.due_date.is_(None), Task.due_date, Task.id).limit(limit)
    return list((await session.scalars(query)).all())


@app.get("/runs", response_model=list[RunOut], dependencies=[Depends(require_token)])
async def list_runs(
    session: Annotated[AsyncSession, Depends(session_dep)],
    limit: Annotated[int, Query(ge=1, le=200)] = 20,
) -> list[AgentRun]:
    query = select(AgentRun).order_by(AgentRun.id.desc()).limit(limit)
    return list((await session.scalars(query)).all())


@app.get("/runs/{run_id}", response_model=RunDetailOut, dependencies=[Depends(require_token)])
async def get_run(run_id: int, session: Annotated[AsyncSession, Depends(session_dep)]) -> AgentRun:
    run = await session.scalar(
        select(AgentRun).where(AgentRun.id == run_id).options(selectinload(AgentRun.tool_calls))
    )
    if run is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "No such run.")
    return run
