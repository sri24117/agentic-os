import os
from collections.abc import AsyncIterator
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from core.config import Settings
from core.db import Base, make_engine, make_session_factory

ROOT = Path(__file__).resolve().parent.parent
TEST_DATABASE_URL = os.environ.get(
    "TEST_DATABASE_URL", "postgresql+asyncpg://agentic:agentic@localhost:5432/agentic_os_test"
)


def alembic_config() -> Config:
    cfg = Config(str(ROOT / "alembic.ini"))
    cfg.set_main_option("script_location", str(ROOT / "migrations"))
    cfg.attributes["database_url"] = TEST_DATABASE_URL
    cfg.attributes["configure_logger"] = False
    return cfg


@pytest.fixture(scope="session")
def migrated_db() -> str:
    """Build the test schema from the migrations (so the migrations are tested too)."""
    cfg = alembic_config()
    try:
        command.downgrade(cfg, "base")
        command.upgrade(cfg, "head")
    except OSError as exc:  # connection refused
        pytest.skip(f"Postgres not reachable at TEST_DATABASE_URL: {exc}")
    return TEST_DATABASE_URL


@pytest.fixture(scope="session")
async def session_factory(migrated_db: str) -> AsyncIterator[async_sessionmaker[AsyncSession]]:
    engine = make_engine(migrated_db)
    yield make_session_factory(engine)
    await engine.dispose()


@pytest.fixture
async def db(session_factory: async_sessionmaker[AsyncSession]) -> AsyncIterator[AsyncSession]:
    """A session on an empty database."""
    tables = ", ".join(t.name for t in Base.metadata.sorted_tables)
    async with session_factory() as session:
        await session.execute(text(f"TRUNCATE {tables} RESTART IDENTITY CASCADE"))
        await session.commit()
        yield session
        await session.rollback()


@pytest.fixture
def settings() -> Settings:
    return Settings(
        _env_file=None,
        database_url=TEST_DATABASE_URL,
        anthropic_model="claude-sonnet-5-5",
        anthropic_refusal_fallback=True,
        agent_max_turns=5,
        agent_max_tokens=4000,
        app_api_token="test-token",
    )
