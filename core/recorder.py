"""Where the agent loop logs runs and tool calls.

`DbRecorder` writes to agent_runs / tool_calls in its own session and commits
each row, so the log survives even when the work it describes fails.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any, Protocol

from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from core.models import AgentRun, ToolCall


@dataclass
class RunSummary:
    status: str  # "done" | "error"
    output_text: str | None
    stop_reason: str | None
    turns: int
    input_tokens: int
    output_tokens: int
    cache_read_tokens: int
    cache_write_tokens: int
    cost_usd: Decimal | None
    error: str | None = None


class Recorder(Protocol):
    async def start_run(self, agent_name: str, model: str, input_text: str) -> int | None: ...

    async def record_tool_call(
        self,
        run_id: int | None,
        *,
        turn: int,
        tool_name: str,
        tool_input: Any,
        output: str,
        is_error: bool,
        duration_ms: int,
    ) -> None: ...

    async def finish_run(self, run_id: int | None, summary: RunSummary) -> None: ...


class NullRecorder:
    async def start_run(self, agent_name: str, model: str, input_text: str) -> int | None:
        return None

    async def record_tool_call(self, run_id: int | None, **_: Any) -> None:
        return None

    async def finish_run(self, run_id: int | None, summary: RunSummary) -> None:
        return None


@dataclass
class MemoryRecorder:
    """Keeps everything in lists; handy in tests and scripts."""

    runs: list[dict[str, Any]] = field(default_factory=list)
    tool_calls: list[dict[str, Any]] = field(default_factory=list)
    summaries: list[RunSummary] = field(default_factory=list)

    async def start_run(self, agent_name: str, model: str, input_text: str) -> int | None:
        self.runs.append({"agent_name": agent_name, "model": model, "input_text": input_text})
        return len(self.runs)

    async def record_tool_call(self, run_id: int | None, **fields: Any) -> None:
        self.tool_calls.append({"run_id": run_id, **fields})

    async def finish_run(self, run_id: int | None, summary: RunSummary) -> None:
        self.summaries.append(summary)


class DbRecorder:
    def __init__(self, session_factory: async_sessionmaker[AsyncSession]) -> None:
        self._factory = session_factory

    async def start_run(self, agent_name: str, model: str, input_text: str) -> int | None:
        async with self._factory() as session:
            run = AgentRun(agent_name=agent_name, model=model, input_text=input_text, status="running")
            session.add(run)
            await session.commit()
            return run.id

    async def record_tool_call(
        self,
        run_id: int | None,
        *,
        turn: int,
        tool_name: str,
        tool_input: Any,
        output: str,
        is_error: bool,
        duration_ms: int,
    ) -> None:
        if run_id is None:
            return
        async with self._factory() as session:
            session.add(
                ToolCall(
                    run_id=run_id,
                    turn=turn,
                    tool_name=tool_name,
                    input=tool_input if isinstance(tool_input, dict) else {"_raw": tool_input},
                    output=output,
                    is_error=is_error,
                    duration_ms=duration_ms,
                )
            )
            await session.commit()

    async def finish_run(self, run_id: int | None, summary: RunSummary) -> None:
        if run_id is None:
            return
        async with self._factory() as session:
            await session.execute(
                update(AgentRun)
                .where(AgentRun.id == run_id)
                .values(
                    status=summary.status,
                    output_text=summary.output_text,
                    stop_reason=summary.stop_reason,
                    turns=summary.turns,
                    input_tokens=summary.input_tokens,
                    output_tokens=summary.output_tokens,
                    cache_read_tokens=summary.cache_read_tokens,
                    cache_write_tokens=summary.cache_write_tokens,
                    cost_usd=summary.cost_usd,
                    error=summary.error,
                    finished_at=datetime.now(UTC),
                )
            )
            await session.commit()
