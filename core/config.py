"""Settings, read from environment variables (and .env in development).

Keys live in the environment, never in code.
"""

from functools import lru_cache
from typing import Literal

from pydantic import field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

Effort = Literal["low", "medium", "high", "xhigh", "max"]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    database_url: str = "postgresql+asyncpg://agentic:agentic@localhost:5432/agentic_os"

    anthropic_model: str = "claude-sonnet-5-5"
    anthropic_effort: Effort | None = None
    anthropic_refusal_fallback: bool = True

    agent_max_turns: int = 10
    agent_max_tokens: int = 16000

    app_api_token: str = ""

    @field_validator("anthropic_effort", mode="before")
    @classmethod
    def _empty_effort_is_none(cls, value: object) -> object:
        return None if value == "" else value


@lru_cache
def get_settings() -> Settings:
    return Settings()
