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


async def test_ui_page_is_served(client) -> None:
    r = await client.get("/")
    assert r.status_code == 200
    assert "text/html" in r.headers["content-type"]
    assert "<title>Agentic OS</title>" in r.text


async def test_tasks_endpoint_lists_open_tasks_most_urgent_first(client, db) -> None:
    from datetime import date

    db.add_all(
        [
            Task(title="low", track="job", priority=3),
            Task(title="done one", track="job", priority=1, status="done"),
            Task(title="urgent later", track="sector", priority=1, due_date=date(2026, 12, 30)),
            Task(title="urgent soon", track="jyutrix", priority=1, due_date=date(2026, 12, 21)),
        ]
    )
    await db.commit()

    r = await client.get("/tasks", headers=AUTH)
    assert r.status_code == 200
    assert [t["title"] for t in r.json()] == ["urgent soon", "urgent later", "low"]

    r = await client.get("/tasks", headers=AUTH, params={"status": "done"})
    assert [t["title"] for t in r.json()] == ["done one"]
    r = await client.get("/tasks", headers=AUTH, params={"track": "sector"})
    assert [t["title"] for t in r.json()] == ["urgent later"]
    assert (await client.get("/tasks", headers=AUTH, params={"status": "maybe"})).status_code == 422
    assert (await client.get("/tasks")).status_code == 401


async def test_runs_endpoints_show_history_and_tool_calls(client) -> None:
    app.state.llm_client = FakeClient(
        response(tool_use_block("tu_1", "list_tasks", {}), stop_reason="tool_use"),
        response(text_block("Nothing open.")),
    )
    run_id = (await client.post("/agent/run", headers=AUTH, json={"message": "what's open?", "agent_name": "hero"})).json()["run_id"]

    runs = (await client.get("/runs", headers=AUTH)).json()
    assert [(r["id"], r["agent_name"], r["output_text"]) for r in runs] == [(run_id, "hero", "Nothing open.")]

    detail = (await client.get(f"/runs/{run_id}", headers=AUTH)).json()
    assert [c["tool_name"] for c in detail["tool_calls"]] == ["list_tasks"]
    assert (await client.get("/runs/999999", headers=AUTH)).status_code == 404
