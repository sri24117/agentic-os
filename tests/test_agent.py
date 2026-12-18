from decimal import Decimal
from types import SimpleNamespace

import pytest
from sqlalchemy import select

from core.agent import REFUSAL_FALLBACK_BETA, Agent, AgentError
from core.models import AgentRun, Task, ToolCall
from core.recorder import DbRecorder, MemoryRecorder
from core.tool_library import registry as shared_registry
from core.tools import ToolContext, ToolRegistry, ToolRegistryError
from tests.fakes import FakeClient, response, text_block, tool_use_block


@pytest.fixture
def reg() -> ToolRegistry:
    r = ToolRegistry()

    @r.register(
        description="Add two numbers.",
        input_schema={
            "type": "object",
            "properties": {"a": {"type": "number"}, "b": {"type": "number"}},
            "required": ["a", "b"],
        },
    )
    def add(a: float, b: float) -> float:
        return a + b

    @r.register(description="Current weather.", input_schema={"type": "object", "properties": {}})
    def weather() -> dict:
        return {"city": "Hyderabad", "temp_c": 24}

    return r


async def test_plain_answer_no_tools(reg, settings) -> None:
    client = FakeClient(response(text_block("Hello Srikanth.")))
    agent = Agent(name="core", registry=reg, client=client, settings=settings)

    result = await agent.run("hi")

    assert result.text == "Hello Srikanth."
    assert result.stop_reason == "end_turn"
    assert result.turns == 1
    assert result.ok
    call = client.calls[0]
    assert "tools" not in call  # no tools given, none sent
    assert call["model"] == "claude-sonnet-5-5"
    assert call["max_tokens"] == 4000
    assert call["betas"] == [REFUSAL_FALLBACK_BETA]
    assert call["fallbacks"] == "default"


async def test_tool_loop_sends_all_results_in_one_message(reg, settings) -> None:
    client = FakeClient(
        response(
            text_block("Let me check."),
            tool_use_block("tu_1", "add", {"a": 2, "b": 3}),
            tool_use_block("tu_2", "weather", {}),
            stop_reason="tool_use",
        ),
        response(text_block("2 + 3 = 5 and it is 24°C."), input_tokens=300, output_tokens=40),
    )
    recorder = MemoryRecorder()
    agent = Agent(
        name="core", registry=reg, tool_names=["add", "weather"], client=client, settings=settings, recorder=recorder
    )

    result = await agent.run("add 2 and 3, and the weather?")

    assert result.text == "2 + 3 = 5 and it is 24°C."
    assert result.turns == 2
    assert [c.name for c in result.tool_calls] == ["add", "weather"]
    assert result.tool_calls[0].output == "5"

    # The tools were offered to the model.
    assert [t["name"] for t in client.calls[0]["tools"]] == ["add", "weather"]

    # Second request: user, assistant (tool calls), user (both results together).
    second = client.calls[1]["messages"]
    assert [m["role"] for m in second] == ["user", "assistant", "user"]
    results = second[2]["content"]
    assert [r["tool_use_id"] for r in results] == ["tu_1", "tu_2"]
    assert all(r["type"] == "tool_result" for r in results)
    assert "is_error" not in results[0]

    # Usage and cost add up across turns (Sonnet 5.5: $2 in / $10 out per MTok).
    assert result.usage.input_tokens == 400
    assert result.usage.output_tokens == 90
    assert result.usage.cost_usd == Decimal("0.001700")

    assert len(recorder.tool_calls) == 2
    assert recorder.summaries[-1].status == "done"


async def test_bad_tool_call_returns_error_and_model_recovers(reg, settings) -> None:
    client = FakeClient(
        response(tool_use_block("tu_1", "add", {"a": "two"}), stop_reason="tool_use"),
        response(tool_use_block("tu_2", "delete_everything", {}), stop_reason="tool_use"),
        response(text_block("Sorry, fixed it: 4.")),
    )
    agent = Agent(name="core", registry=reg, tool_names=["add"], client=client, settings=settings)

    result = await agent.run("add two and two")

    assert result.text == "Sorry, fixed it: 4."
    first_result = client.calls[1]["messages"][2]["content"][0]
    assert first_result["is_error"] is True
    assert "Invalid input for add" in first_result["content"]
    # A tool the agent was not given is refused even if it exists elsewhere.
    second_result = client.calls[2]["messages"][4]["content"][0]
    assert second_result["is_error"] is True


async def test_max_turns_stops_the_loop(reg, settings) -> None:
    looping = [response(tool_use_block(f"tu_{i}", "weather", {}), stop_reason="tool_use") for i in range(10)]
    client = FakeClient(*looping)
    agent = Agent(name="core", registry=reg, tool_names=["weather"], client=client, settings=settings)

    result = await agent.run("loop forever")

    assert result.stop_reason == "max_turns"
    assert result.turns == settings.agent_max_turns
    assert len(client.calls) == settings.agent_max_turns
    assert not result.ok


async def test_refusal_is_reported_not_raised(reg, settings) -> None:
    client = FakeClient(
        response(stop_reason="refusal", stop_details=SimpleNamespace(type="refusal", category="cyber"))
    )
    agent = Agent(name="core", registry=reg, client=client, settings=settings)

    result = await agent.run("something it declines")

    assert result.stop_reason == "refusal"
    assert "declined" in result.text and "cyber" in result.text


async def test_pause_turn_continues(reg, settings) -> None:
    client = FakeClient(response(text_block("..."), stop_reason="pause_turn"), response(text_block("done")))
    agent = Agent(name="core", registry=reg, client=client, settings=settings)
    result = await agent.run("long one")
    assert (result.text, result.turns) == ("done", 2)


async def test_settings_switch_off_fallback_and_set_effort(reg, settings) -> None:
    settings.anthropic_refusal_fallback = False
    settings.anthropic_effort = "low"
    client = FakeClient(response(text_block("ok")))
    agent = Agent(name="core", registry=reg, client=client, settings=settings, model="claude-haiku-5-5")
    await agent.run("hi")
    call = client.calls[0]
    assert "betas" not in call and "fallbacks" not in call
    assert call["output_config"] == {"effort": "low"}
    assert call["model"] == "claude-haiku-5-5"


async def test_unknown_model_cost_is_none(reg, settings) -> None:
    client = FakeClient(response(text_block("ok"), model="some-future-model"))
    agent = Agent(name="core", registry=reg, client=client, settings=settings)
    result = await agent.run("hi")
    assert result.usage.cost_usd is None


def test_typo_in_tool_list_fails_fast(reg, settings) -> None:
    with pytest.raises(ToolRegistryError):
        Agent(name="core", registry=reg, tool_names=["ad"], client=FakeClient(), settings=settings)


async def test_api_error_is_wrapped_and_logged(reg, settings) -> None:
    recorder = MemoryRecorder()
    client = FakeClient(RuntimeError("network down"))
    agent = Agent(name="core", registry=reg, client=client, settings=settings, recorder=recorder)
    with pytest.raises(AgentError, match="network down"):
        await agent.run("hi")
    assert recorder.summaries[-1].status == "error"


async def test_shared_tools_and_db_logging(db, session_factory, settings) -> None:
    """End to end on Postgres: the model adds a task, lists tasks, and every call is logged."""
    client = FakeClient(
        response(
            tool_use_block(
                "tu_1", "add_task", {"title": "Set up agentic-os repo", "track": "job", "priority": 1, "due_date": "2026-12-21"}
            ),
            stop_reason="tool_use",
        ),
        response(tool_use_block("tu_2", "list_tasks", {}), stop_reason="tool_use"),
        response(text_block("Added it. You have 1 open task.")),
    )
    agent = Agent(
        name="hero",
        registry=shared_registry,
        tool_names=["add_task", "list_tasks"],
        client=client,
        settings=settings,
        recorder=DbRecorder(session_factory),
    )

    result = await agent.run("remind me to set up the repo on Monday", ctx=ToolContext(session=db))
    await db.commit()

    assert result.text == "Added it. You have 1 open task."
    tasks = (await db.scalars(select(Task))).all()
    assert [(t.title, t.track, t.priority, str(t.due_date)) for t in tasks] == [
        ("Set up agentic-os repo", "job", 1, "2026-12-21")
    ]
    assert '"count": 1' in result.tool_calls[1].output

    async with session_factory() as s:
        run = await s.get(AgentRun, result.run_id)
        assert run.status == "done"
        assert run.agent_name == "hero"
        assert run.turns == 3
        assert run.cost_usd == Decimal("0.002100")
        assert run.finished_at is not None
        calls = (await s.scalars(select(ToolCall).where(ToolCall.run_id == run.id).order_by(ToolCall.id))).all()
        assert [(c.turn, c.tool_name, c.is_error) for c in calls] == [(1, "add_task", False), (2, "list_tasks", False)]
        assert calls[0].input["title"] == "Set up agentic-os repo"
