"""FastAPI app: health check, the tool list, and a way to run an agent over HTTP.

Week 2 puts the Telegram bot and the scheduler in front of the same core.
"""

from __future__ import annotations

import hmac
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from decimal import Decimal
from typing import Annotated, Any

from fastapi import Depends, FastAPI, HTTPException, Request, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, Field
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from core.agent import Agent, AgentError
from core.config import Settings, get_settings
from core.db import make_engine, make_session_factory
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


class ToolOut(BaseModel):
    name: str
    description: str
    requires_approval: bool
    input_schema: dict[str, Any]


# --- routes -------------------------------------------------------------------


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
