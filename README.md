# Agentic OS

One hero agent you message on Telegram that plans your day and hands work to
three helper agents (content, marketing, interview coach), all built on one
shared Python core.

This repo is **v0.1 in progress**. Week 1 (the core) is done:

- FastAPI app with Postgres, configured from `.env`
- `core/agent.py`: one agent loop that takes any system prompt and any list of tools
- `core/tools.py`: a tool registry where each tool is a Python function plus a JSON schema, registered by name
- Tables: `goals`, `tasks`, `notes`, `posts`, `leads`, `interview_log`, plus `agent_runs` and `tool_calls` so every tool call is logged with its input, output and the run's cost
- Two first tools on the registry: `add_task` and `list_tasks`
- 35 tests, run in CI against a real Postgres

## How it fits together

```
You on Telegram (week 2)
        │
   Hero agent ── content agent / marketing agent / interview coach (weeks 3–5)
        │
Shared core: Claude API · tool registry · Postgres memory · scheduler (week 2)
```

Every agent is the same loop with a different prompt and tool list:

```python
from core.agent import Agent
from core.tool_library import registry
from core.tools import ToolContext

hero = Agent(
    name="hero",
    registry=registry,
    system_prompt="You are Srikanth's chief of staff...",
    tool_names=["list_tasks", "add_task"],
)
result = await hero.run("What should I do today?", ctx=ToolContext(session=session))
print(result.text, result.usage.cost_usd)
```

The loop:

1. Sends the conversation and the agent's tool schemas to Claude.
2. Runs every tool Claude asks for through the registry, which checks the input against the
   tool's JSON schema first. Bad input, unknown tools and exceptions go back to Claude as
   `is_error` results so it can correct itself.
3. Sends all of that turn's results back in one message and repeats, until Claude ends its
   turn, it hits `AGENT_MAX_TURNS`, or the request is refused.
4. Logs the run (tokens, cost, outcome) and each tool call to Postgres.

## Layout

```
app/main.py              FastAPI: /, /health, /tools, /tasks, /runs, /agent/run
app/static/index.html    the web UI
core/config.py           settings from environment variables
core/db.py               async SQLAlchemy engine and sessions
core/models.py           tables
core/tools.py            ToolRegistry, ToolContext
core/agent.py            the shared agent loop
core/recorder.py         logs runs and tool calls (DbRecorder, MemoryRecorder)
core/pricing.py          cost per run from token usage
core/tool_library/       tools registered on the shared registry
migrations/              Alembic migrations
tests/                   pytest suite (uses a fake Claude client, never the real API)
```

## Run it locally

### With Docker (what runs on Coolify)

```bash
cp .env.example .env        # then fill in ANTHROPIC_API_KEY and APP_API_TOKEN
docker compose up -d --build
curl localhost:8000/health
```

The API container applies migrations on start (`alembic upgrade head`).

### Without Docker

Needs Python 3.12+ and a Postgres 16 you can reach.

```bash
python -m venv .venv && source .venv/bin/activate
pip install -r requirements-dev.txt
cp .env.example .env        # point DATABASE_URL at your Postgres
alembic upgrade head
uvicorn app.main:app --reload
```

Claude credentials: on your own machine, `ant auth login` (browser sign-in, no key to copy)
or set `ANTHROPIC_API_KEY`. In Docker or on the VPS, set `ANTHROPIC_API_KEY` in `.env`.
If you use Claude Code and it warns that its own `/login` is expiring or has ended, run
`/login` there before going on, or it can switch to the `ant` sign-in and bill that account.
Set a monthly spend limit in the Anthropic console.

### Open the web UI

Go to http://localhost:8000, paste your `APP_API_TOKEN` and press **Connect**. You can chat with
the hero, see open tasks, and open any past run to see its tool calls, tokens and cost.
The page is one file, `app/static/index.html`, with no build step.

### Try an agent from the command line

```bash
curl -s localhost:8000/agent/run \
  -H "Authorization: Bearer $APP_API_TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"message": "Add a high-priority task to set up the Telegram bot by 28 Dec, then list my tasks."}'
```

The answer includes the text, the tool calls, tokens and cost. `GET /tools` lists the registry.
Both need `APP_API_TOKEN`; with it empty they return 503.

## Tests

```bash
createdb agentic_os_test     # once
TEST_DATABASE_URL=postgresql+asyncpg://USER:PASS@localhost:5432/agentic_os_test pytest -q
```

The test schema is built from the Alembic migrations, and one test fails if `core/models.py`
changes without a migration (`alembic revision --autogenerate -m "..."`).

## Add a tool

```python
# core/tool_library/notes.py, then import it in core/tool_library/__init__.py
from core.tool_library import registry
from core.tools import ToolContext

@registry.register(
    description="Save a build note. Use it when Srikanth sends an /update.",
    input_schema={
        "type": "object",
        "properties": {"body": {"type": "string", "minLength": 1}},
        "required": ["body"],
        "additionalProperties": False,
    },
)
async def log_note(ctx: ToolContext, body: str) -> dict:
    ...
```

A tool that posts, sends a message or deletes data is registered with
`requires_approval=True`. The registry never runs it on an agent's say-so; it tells the model
to draft instead. Approval on Telegram comes with the bot.

## Configuration

| Variable | Default | What it does |
|---|---|---|
| `DATABASE_URL` | local Postgres | asyncpg URL |
| `ANTHROPIC_MODEL` | `claude-sonnet-5-5` | swap the model here |
| `ANTHROPIC_EFFORT` | model default | `low` … `max`; use `low` for the daily brief to save cost |
| `ANTHROPIC_REFUSAL_FALLBACK` | `true` | server-side fallback to another model when a request is refused |
| `AGENT_MAX_TURNS` | `10` | stop a runaway loop |
| `AGENT_MAX_TOKENS` | `16000` | per response |
| `APP_API_TOKEN` | empty | bearer token for `/tools` and `/agent/run` |

## Safety rules (from the plan)

- Agents draft; you send. Nothing posts, messages a lead or deletes data without your yes.
- The bot answers only your Telegram user ID (week 2). Keys live in environment variables.
- Every tool call is logged with its input and output; every run with its tokens and cost.

## Roadmap

- **Week 2, hero agent:** Telegram bot locked to your user ID; `read_goals` and `log_note`;
  7 AM brief and Sunday review on a scheduler; deploy to Coolify.
- **Week 3:** content agent as a helper the hero can call; `/update` notes flow into posts.
- **Week 4:** interview coach.
- **Week 5:** marketing agent and the 7 PM team summary.
- **Week 6:** Langfuse tracing, README diagram, demo video.
