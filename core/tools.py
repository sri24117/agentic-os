"""Tool registry.

Each tool is a Python function plus a JSON schema, registered by name.
An agent gets a list of tool names; the loop sends their schemas to Claude
and runs whatever Claude asks for through `ToolRegistry.execute`.

Tools that post, send a message or delete data are registered with
`requires_approval=True`. The registry never runs those on an agent's say-so:
it hands the model an error telling it to draft instead. Approval through
Telegram arrives in week 2.
"""

from __future__ import annotations

import inspect
import json
from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal
from typing import Any

from jsonschema import Draft202012Validator
from jsonschema.exceptions import SchemaError
from sqlalchemy.ext.asyncio import AsyncSession

ToolFunc = Callable[..., Any] | Callable[..., Awaitable[Any]]

APPROVAL_MESSAGE = (
    "Not run: '{name}' needs Srikanth's approval before it can act. "
    "Draft the content instead and say it is waiting for his yes."
)


@dataclass
class ToolContext:
    """What a tool function can reach. Add fields here, not globals."""

    session: AsyncSession | None = None
    agent_name: str = ""
    extra: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class Tool:
    name: str
    description: str
    input_schema: dict[str, Any]
    func: ToolFunc
    requires_approval: bool = False

    @property
    def takes_ctx(self) -> bool:
        return "ctx" in inspect.signature(self.func).parameters

    def definition(self) -> dict[str, Any]:
        """The tool as the Messages API expects it."""
        return {"name": self.name, "description": self.description, "input_schema": self.input_schema}


@dataclass(frozen=True)
class ToolOutcome:
    content: str
    is_error: bool = False


class ToolRegistryError(ValueError):
    pass


def _json_default(value: Any) -> Any:
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    if isinstance(value, Decimal):
        return str(value)
    raise TypeError(f"{type(value).__name__} is not JSON serializable")


def to_text(result: Any) -> str:
    if result is None:
        return "ok"
    if isinstance(result, str):
        return result
    return json.dumps(result, default=_json_default, ensure_ascii=False)


class ToolRegistry:
    def __init__(self) -> None:
        self._tools: dict[str, Tool] = {}
        self._validators: dict[str, Draft202012Validator] = {}

    # --- registration -------------------------------------------------

    def add(self, tool: Tool) -> Tool:
        if not tool.name.replace("_", "").isalnum() or len(tool.name) > 64:
            raise ToolRegistryError(f"Bad tool name {tool.name!r}: use letters, digits and _ (max 64).")
        if tool.name in self._tools:
            raise ToolRegistryError(f"Tool {tool.name!r} is already registered.")
        if tool.input_schema.get("type") != "object":
            raise ToolRegistryError(f"Tool {tool.name!r}: input_schema must have type 'object'.")
        try:
            Draft202012Validator.check_schema(tool.input_schema)
        except SchemaError as exc:
            raise ToolRegistryError(f"Tool {tool.name!r}: invalid input_schema: {exc.message}") from exc
        self._tools[tool.name] = tool
        self._validators[tool.name] = Draft202012Validator(
            tool.input_schema, format_checker=Draft202012Validator.FORMAT_CHECKER
        )
        return tool

    def register(
        self,
        *,
        description: str,
        input_schema: dict[str, Any],
        name: str | None = None,
        requires_approval: bool = False,
    ) -> Callable[[ToolFunc], ToolFunc]:
        """Decorator: `@registry.register(description=..., input_schema=...)`."""

        def decorator(func: ToolFunc) -> ToolFunc:
            self.add(
                Tool(
                    name=name or func.__name__,
                    description=description,
                    input_schema=input_schema,
                    func=func,
                    requires_approval=requires_approval,
                )
            )
            return func

        return decorator

    # --- lookup -------------------------------------------------------

    def __contains__(self, name: str) -> bool:
        return name in self._tools

    def get(self, name: str) -> Tool:
        try:
            return self._tools[name]
        except KeyError:
            raise ToolRegistryError(f"Unknown tool {name!r}.") from None

    def names(self) -> list[str]:
        return sorted(self._tools)

    def tools(self, names: Iterable[str] | None = None) -> list[Tool]:
        return [self.get(n) for n in (self.names() if names is None else names)]

    def definitions(self, names: Iterable[str] | None = None) -> list[dict[str, Any]]:
        return [t.definition() for t in self.tools(names)]

    # --- execution ----------------------------------------------------

    async def execute(
        self,
        name: str,
        tool_input: Any,
        ctx: ToolContext | None = None,
        *,
        allowed: Iterable[str] | None = None,
    ) -> ToolOutcome:
        """Run a tool and always return an outcome; errors go back to the model as is_error."""
        if allowed is not None and name not in set(allowed):
            return ToolOutcome(f"Tool {name!r} is not available to this agent.", is_error=True)
        tool = self._tools.get(name)
        if tool is None:
            return ToolOutcome(f"Unknown tool {name!r}.", is_error=True)
        if not isinstance(tool_input, dict):
            return ToolOutcome("Tool input must be a JSON object.", is_error=True)

        errors = sorted(self._validators[name].iter_errors(tool_input), key=lambda e: list(e.path))
        if errors:
            details = "; ".join(
                f"{'/'.join(map(str, e.path)) or '(input)'}: {e.message}" for e in errors[:5]
            )
            return ToolOutcome(f"Invalid input for {name}: {details}", is_error=True)

        if tool.requires_approval:
            return ToolOutcome(APPROVAL_MESSAGE.format(name=name), is_error=True)

        kwargs = dict(tool_input)
        if tool.takes_ctx:
            kwargs["ctx"] = ctx or ToolContext()
        try:
            result = tool.func(**kwargs)
            if inspect.isawaitable(result):
                result = await result
        except Exception as exc:  # noqa: BLE001 - the model should see the failure and recover
            return ToolOutcome(f"{name} failed: {type(exc).__name__}: {exc}", is_error=True)
        return ToolOutcome(to_text(result))
