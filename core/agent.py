"""The shared agent loop.

Every Agentic OS agent (hero, content, marketing, interview coach) is this
loop with a different system prompt and a different list of tool names.

    agent = Agent(name="hero", system_prompt=HERO_PROMPT, tool_names=["list_tasks", "add_task"])
    result = await agent.run("What should I do today?", ctx=ToolContext(session=session))

The loop calls Claude, runs any tools Claude asks for through the registry,
sends all results back in one message, and stops when Claude ends its turn,
hits a limit, or refuses.
"""

from __future__ import annotations

import time
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any

from core.config import Settings, get_settings
from core.pricing import cost_usd
from core.recorder import NullRecorder, Recorder, RunSummary
from core.tools import ToolContext, ToolRegistry

REFUSAL_FALLBACK_BETA = "server-side-fallback-2026-07-01"
DEFAULT_SYSTEM_PROMPT = (
    "You are a helpful assistant inside Agentic OS, Srikanth's personal agent system. "
    "Use the tools you have when they help. You draft and suggest; you never post, "
    "send or delete anything without his approval."
)


@dataclass
class ToolCallRecord:
    turn: int
    name: str
    input: Any
    output: str
    is_error: bool
    duration_ms: int


@dataclass
class Usage:
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_tokens: int = 0
    cache_write_tokens: int = 0
    cost_usd: Decimal | None = Decimal("0")

    def add(self, model: str, usage: Any) -> None:
        inp = getattr(usage, "input_tokens", 0) or 0
        out = getattr(usage, "output_tokens", 0) or 0
        read = getattr(usage, "cache_read_input_tokens", 0) or 0
        write = getattr(usage, "cache_creation_input_tokens", 0) or 0
        self.input_tokens += inp
        self.output_tokens += out
        self.cache_read_tokens += read
        self.cache_write_tokens += write
        turn_cost = cost_usd(model, inp, out, read, write)
        # One unpriced turn makes the total unknown rather than wrong.
        self.cost_usd = None if turn_cost is None or self.cost_usd is None else self.cost_usd + turn_cost


@dataclass
class AgentResult:
    text: str
    stop_reason: str
    turns: int
    model: str
    usage: Usage
    tool_calls: list[ToolCallRecord] = field(default_factory=list)
    run_id: int | None = None
    messages: list[dict[str, Any]] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return self.stop_reason in {"end_turn", "stop_sequence"}


class AgentError(RuntimeError):
    pass


def _text_of(content: Iterable[Any]) -> str:
    return "\n".join(b.text for b in content if getattr(b, "type", None) == "text" and b.text).strip()


class Agent:
    def __init__(
        self,
        *,
        name: str,
        registry: ToolRegistry,
        system_prompt: str = DEFAULT_SYSTEM_PROMPT,
        tool_names: Sequence[str] | None = None,
        client: Any = None,
        settings: Settings | None = None,
        recorder: Recorder | None = None,
        model: str | None = None,
    ) -> None:
        self.name = name
        self.registry = registry
        self.system_prompt = system_prompt
        self.settings = settings or get_settings()
        self.model = model or self.settings.anthropic_model
        self.recorder: Recorder = recorder or NullRecorder()
        self._client = client
        # Fail fast on a typo in an agent's tool list.
        self.tool_names: list[str] = list(tool_names) if tool_names is not None else []
        for tool_name in self.tool_names:
            registry.get(tool_name)

    @property
    def client(self) -> Any:
        if self._client is None:
            from anthropic import AsyncAnthropic

            self._client = AsyncAnthropic()
        return self._client

    async def _call_model(self, messages: list[dict[str, Any]]) -> Any:
        params: dict[str, Any] = {
            "model": self.model,
            "max_tokens": self.settings.agent_max_tokens,
            "system": self.system_prompt,
            "messages": messages,
        }
        if self.tool_names:
            params["tools"] = self.registry.definitions(self.tool_names)
        if self.settings.anthropic_effort:
            params["output_config"] = {"effort": self.settings.anthropic_effort}
        if self.settings.anthropic_refusal_fallback:
            return await self.client.beta.messages.create(
                **params, betas=[REFUSAL_FALLBACK_BETA], fallbacks="default"
            )
        return await self.client.messages.create(**params)

    async def run(self, user_message: str, ctx: ToolContext | None = None) -> AgentResult:
        ctx = ctx or ToolContext()
        ctx.agent_name = ctx.agent_name or self.name
        run_id = await self.recorder.start_run(self.name, self.model, user_message)

        messages: list[dict[str, Any]] = [{"role": "user", "content": user_message}]
        usage = Usage()
        calls: list[ToolCallRecord] = []
        model_used = self.model
        stop_reason = "max_turns"
        text = ""
        turn = 0

        try:
            for turn in range(1, self.settings.agent_max_turns + 1):
                response = await self._call_model(messages)
                model_used = getattr(response, "model", None) or self.model
                usage.add(model_used, response.usage)
                stop_reason = response.stop_reason or "unknown"
                text = _text_of(response.content)

                if stop_reason == "refusal":
                    details = getattr(response, "stop_details", None)
                    category = getattr(details, "category", None)
                    text = text or f"The model declined this request{f' ({category})' if category else ''}."
                    break

                # Send the whole content back (thinking blocks included) so the history stays intact.
                messages.append({"role": "assistant", "content": response.content})

                if stop_reason == "pause_turn":
                    continue
                if stop_reason != "tool_use":
                    break  # end_turn, max_tokens, stop_sequence

                results = []
                for block in response.content:
                    if getattr(block, "type", None) != "tool_use":
                        continue
                    started = time.perf_counter()
                    outcome = await self.registry.execute(
                        block.name, block.input, ctx, allowed=self.tool_names
                    )
                    duration_ms = int((time.perf_counter() - started) * 1000)
                    record = ToolCallRecord(turn, block.name, block.input, outcome.content, outcome.is_error, duration_ms)
                    calls.append(record)
                    await self.recorder.record_tool_call(
                        run_id,
                        turn=turn,
                        tool_name=block.name,
                        tool_input=block.input,
                        output=outcome.content,
                        is_error=outcome.is_error,
                        duration_ms=duration_ms,
                    )
                    result: dict[str, Any] = {
                        "type": "tool_result",
                        "tool_use_id": block.id,
                        "content": outcome.content,
                    }
                    if outcome.is_error:
                        result["is_error"] = True
                    results.append(result)
                # All results for one turn go back in a single user message.
                messages.append({"role": "user", "content": results})
            else:
                stop_reason = "max_turns"
        except Exception as exc:
            await self.recorder.finish_run(
                run_id,
                RunSummary(
                    status="error",
                    output_text=text or None,
                    stop_reason=stop_reason,
                    turns=turn,
                    input_tokens=usage.input_tokens,
                    output_tokens=usage.output_tokens,
                    cache_read_tokens=usage.cache_read_tokens,
                    cache_write_tokens=usage.cache_write_tokens,
                    cost_usd=usage.cost_usd,
                    error=f"{type(exc).__name__}: {exc}",
                ),
            )
            raise AgentError(f"Agent {self.name!r} failed on turn {turn}: {exc}") from exc

        await self.recorder.finish_run(
            run_id,
            RunSummary(
                status="done",
                output_text=text,
                stop_reason=stop_reason,
                turns=turn,
                input_tokens=usage.input_tokens,
                output_tokens=usage.output_tokens,
                cache_read_tokens=usage.cache_read_tokens,
                cache_write_tokens=usage.cache_write_tokens,
                cost_usd=usage.cost_usd,
            ),
        )
        return AgentResult(
            text=text,
            stop_reason=stop_reason,
            turns=turn,
            model=model_used,
            usage=usage,
            tool_calls=calls,
            run_id=run_id,
            messages=messages,
        )
