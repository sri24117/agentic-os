import pytest

from core.tools import APPROVAL_MESSAGE, Tool, ToolContext, ToolRegistry, ToolRegistryError

ECHO_SCHEMA = {
    "type": "object",
    "properties": {"text": {"type": "string"}, "times": {"type": "integer", "minimum": 1}},
    "required": ["text"],
    "additionalProperties": False,
}


@pytest.fixture
def reg() -> ToolRegistry:
    r = ToolRegistry()

    @r.register(description="Echo text back.", input_schema=ECHO_SCHEMA)
    def echo(text: str, times: int = 1) -> str:
        return text * times

    @r.register(description="Async tool that sees the context.", input_schema={"type": "object", "properties": {}})
    async def whoami(ctx: ToolContext) -> dict:
        return {"agent": ctx.agent_name}

    @r.register(description="Always fails.", input_schema={"type": "object", "properties": {}})
    def boom() -> None:
        raise ValueError("kaboom")

    @r.register(
        description="Sends a message.",
        input_schema={"type": "object", "properties": {"to": {"type": "string"}}},
        requires_approval=True,
    )
    def send_message(to: str) -> str:  # pragma: no cover - must never run
        raise AssertionError("approval-gated tool ran")

    return r


def test_register_by_name_and_definitions(reg: ToolRegistry) -> None:
    assert reg.names() == ["boom", "echo", "send_message", "whoami"]
    assert "echo" in reg
    assert reg.definitions(["echo"]) == [
        {"name": "echo", "description": "Echo text back.", "input_schema": ECHO_SCHEMA}
    ]


def test_duplicate_and_bad_tools_are_rejected(reg: ToolRegistry) -> None:
    with pytest.raises(ToolRegistryError, match="already registered"):
        reg.add(Tool("echo", "again", {"type": "object"}, lambda: None))
    with pytest.raises(ToolRegistryError, match="Bad tool name"):
        reg.add(Tool("has space", "x", {"type": "object"}, lambda: None))
    with pytest.raises(ToolRegistryError, match="type 'object'"):
        reg.add(Tool("listy", "x", {"type": "array"}, lambda: None))
    with pytest.raises(ToolRegistryError, match="invalid input_schema"):
        reg.add(Tool("badschema", "x", {"type": "object", "properties": {"a": {"type": "nope"}}}, lambda: None))
    with pytest.raises(ToolRegistryError, match="Unknown tool"):
        reg.get("missing")


async def test_execute_sync_and_async(reg: ToolRegistry) -> None:
    out = await reg.execute("echo", {"text": "ab", "times": 2})
    assert (out.content, out.is_error) == ("abab", False)

    out = await reg.execute("whoami", {}, ToolContext(agent_name="hero"))
    assert out.content == '{"agent": "hero"}'


async def test_invalid_input_goes_back_as_error(reg: ToolRegistry) -> None:
    out = await reg.execute("echo", {"times": 0, "extra": 1})
    assert out.is_error
    assert "Invalid input for echo" in out.content
    assert "'text' is a required property" in out.content

    out = await reg.execute("echo", ["not", "a", "dict"])
    assert out.is_error


async def test_tool_exception_becomes_error_result(reg: ToolRegistry) -> None:
    out = await reg.execute("boom", {})
    assert out.is_error
    assert out.content == "boom failed: ValueError: kaboom"


async def test_unknown_and_not_allowed_tools(reg: ToolRegistry) -> None:
    assert (await reg.execute("nope", {})).is_error
    out = await reg.execute("echo", {"text": "x"}, allowed=["whoami"])
    assert out.is_error and "not available" in out.content


async def test_approval_gated_tool_never_runs(reg: ToolRegistry) -> None:
    out = await reg.execute("send_message", {"to": "lead"})
    assert out.is_error
    assert out.content == APPROVAL_MESSAGE.format(name="send_message")


async def test_date_format_is_checked() -> None:
    r = ToolRegistry()

    @r.register(
        description="d",
        input_schema={"type": "object", "properties": {"d": {"type": "string", "format": "date"}}},
    )
    def takes_date(d: str) -> str:
        return d

    assert (await r.execute("takes_date", {"d": "2026-12-21"})).content == "2026-12-21"
    assert (await r.execute("takes_date", {"d": "21/12/2026"})).is_error
