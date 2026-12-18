from collections.abc import AsyncIterator

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select

from app.main import app, settings_dep
from core.models import AgentRun, Task
from tests.fakes import FakeClient, response, text_block, tool_use_block

AUTH = {"Authorization": "Bearer test-token"}


@pytest.fixture
async def client(db, session_factory, settings) -> AsyncIterator[AsyncClient]:
    app.state.session_factory = session_factory
    app.state.engine = session_factory.kw["bind"]
    app.state.llm_client = FakeClient()
    app.dependency_overrides[settings_dep] = lambda: settings
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        yield c
    app.dependency_overrides.clear()


async def test_health(client) -> None:
    r = await client.get("/health")
    assert r.status_code == 200
    assert r.json() == {"status": "ok", "database": "ok"}


async def test_token_is_required(client, settings) -> None:
    assert (await client.get("/tools")).status_code == 401
    assert (await client.get("/tools", headers={"Authorization": "Bearer wrong"})).status_code == 401
    settings.app_api_token = ""
    assert (await client.get("/tools", headers=AUTH)).status_code == 503


async def test_tools_lists_the_registry(client) -> None:
    r = await client.get("/tools", headers=AUTH)
    assert r.status_code == 200
    names = [t["name"] for t in r.json()]
    assert names == ["add_task", "list_tasks"]


async def test_agent_run_end_to_end(client, session_factory) -> None:
    app.state.llm_client = FakeClient(
        response(tool_use_block("tu_1", "add_task", {"title": "Record a Sribuilds reel", "track": "sribuilds"}), stop_reason="tool_use"),
        response(text_block("Saved.")),
    )
    r = await client.post("/agent/run", headers=AUTH, json={"message": "remind me to record a reel"})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["text"] == "Saved."
    assert body["turns"] == 2
    assert body["tool_calls"][0]["name"] == "add_task"
    assert body["run_id"] is not None

    async with session_factory() as s:
        assert [t.title for t in (await s.scalars(select(Task))).all()] == ["Record a Sribuilds reel"]
        assert (await s.get(AgentRun, body["run_id"])).status == "done"


async def test_agent_run_rejects_unknown_tools(client) -> None:
    r = await client.post("/agent/run", headers=AUTH, json={"message": "hi", "tools": ["send_whatsapp"]})
    assert r.status_code == 422


async def test_model_failure_is_502_and_rolls_back(client, session_factory) -> None:
    app.state.llm_client = FakeClient(
        response(tool_use_block("tu_1", "add_task", {"title": "half done", "track": "job"}), stop_reason="tool_use"),
        RuntimeError("API timed out"),
    )
    r = await client.post("/agent/run", headers=AUTH, json={"message": "hi"})
    assert r.status_code == 502
    async with session_factory() as s:
        assert (await s.scalars(select(Task))).all() == []  # the half-finished write was rolled back
        run = (await s.scalars(select(AgentRun))).one()
        assert run.status == "error" and "API timed out" in run.error
