"""Application configuration.

The environment is read once here; every other module asks ``get_settings()``.
Secrets never have real defaults: the placeholder values below only match the
local docker-compose demo and can always be overridden from the environment.
"""

from __future__ import annotations

import os
from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = PROJECT_ROOT / "data"

LlmBackend = Literal["auto", "gemini", "fake"]
LlmFault = Literal["none", "timeout", "bad_output", "first_timeout"]
EmbeddingBackend = Literal["auto", "e5", "hash"]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=PROJECT_ROOT / ".env",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    app_env: str = "development"

    # Databases
    postgres_dsn: str = "postgresql://shramii:shramii_local_dev@localhost:5433/shramii"
    mongo_uri: str = "mongodb://shramii:shramii_local_dev@localhost:27018/?authSource=admin"
    mongo_db: str = "shramii"

    # Language model
    llm_backend: LlmBackend = "auto"
    gemini_api_key: str | None = None
    gemini_model: str = "gemini-3.5-flash-lite"
    llm_timeout_seconds: float = 15.0
    llm_fault: LlmFault = "none"

    # Embeddings / RAG
    embedding_backend: EmbeddingBackend = "auto"
    embedding_model: str = "intfloat/multilingual-e5-small"
    rag_top_k: int = 3
    rag_min_score_hash: float = 0.42
    rag_min_score_e5: float = 0.80

    # LangSmith tracing
    langsmith_tracing: bool = False
    langsmith_api_key: str | None = None
    langsmith_project: str = "shramii-voice-agent"
    langsmith_endpoint: str = "https://api.smith.langchain.com"

    # API
    cors_origins: str = "http://localhost:5173,http://127.0.0.1:5173"
    max_speech_chars: int = 500

    # Calling policy (24h clock). The run is an evening-before preview; these
    # hours bound when the live telephony adapter would be allowed to dial.
    calling_hour_start: int = 9
    calling_hour_end: int = 20

    @field_validator("gemini_api_key", "langsmith_api_key", mode="before")
    @classmethod
    def _blank_is_none(cls, value: str | None) -> str | None:
        if value is None:
            return None
        value = str(value).strip()
        return value or None

    @property
    def cors_origin_list(self) -> list[str]:
        return [origin.strip() for origin in self.cors_origins.split(",") if origin.strip()]

    @property
    def resolved_llm_backend(self) -> Literal["gemini", "fake"]:
        """Which model adapter ``build_chat_model`` will use."""
        if self.llm_backend == "gemini":
            return "gemini"
        if self.llm_backend == "auto" and self.gemini_api_key:
            return "gemini"
        return "fake"

    @property
    def langsmith_enabled(self) -> bool:
        return bool(self.langsmith_tracing and self.langsmith_api_key)


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Return the process-wide settings object (cached)."""
    settings = Settings()
    export_tracing_env(settings)
    return settings


def export_tracing_env(settings: Settings) -> None:
    """Mirror LangSmith settings into the process environment.

    LangSmith reads its configuration from ``os.environ`` when a trace starts,
    so values coming from ``.env`` must be exported explicitly.
    """
    if not settings.langsmith_enabled:
        return
    os.environ.setdefault("LANGSMITH_TRACING", "true")
    os.environ.setdefault("LANGSMITH_API_KEY", settings.langsmith_api_key or "")
    os.environ.setdefault("LANGSMITH_PROJECT", settings.langsmith_project)
    os.environ.setdefault("LANGSMITH_ENDPOINT", settings.langsmith_endpoint)


def reset_settings_cache() -> None:
    """Clear the cached settings (used by tests that change the environment)."""
    get_settings.cache_clear()
