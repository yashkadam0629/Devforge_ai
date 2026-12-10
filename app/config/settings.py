"""Application settings loaded from environment variables / .env.

All secrets come from the environment. Nothing sensitive is hardcoded.
"""
from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Annotated, Literal

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

BASE_DIR = Path(__file__).resolve().parents[2]

ProviderName = Literal["groq", "openai", "anthropic", "gemini"]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=BASE_DIR / ".env",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    # --- Application ---
    app_name: str = "DevForge AI"
    app_env: Literal["development", "production", "test"] = "development"
    debug: bool = False
    host: str = "127.0.0.1"
    port: int = 8000
    cors_origins: Annotated[list[str], NoDecode] = Field(default_factory=lambda: ["http://127.0.0.1:8000", "http://localhost:8000"])

    # --- Database ---
    # SQLite for development; set e.g. postgresql+psycopg://user:pass@host/db for production.
    database_url: str = f"sqlite:///{(BASE_DIR / 'devforge.db').as_posix()}"

    # --- Paths ---
    generated_projects_dir: Path = BASE_DIR / "generated_projects"
    knowledge_base_dir: Path = BASE_DIR / "knowledge_base"
    logs_dir: Path = BASE_DIR / "logs"
    frontend_dir: Path = BASE_DIR / "frontend"

    # --- LLM ---
    default_llm_provider: ProviderName = "groq"
    groq_api_key: str | None = None
    openai_api_key: str | None = None
    anthropic_api_key: str | None = None
    gemini_api_key: str | None = None

    # Model names are configuration, not code: override in .env as providers release new models.
    groq_model: str = "llama-3.3-70b-versatile"
    openai_model: str = "gpt-4o-mini"
    anthropic_model: str = "claude-sonnet-5-5"
    gemini_model: str = "gemini-2.5-flash"

    llm_timeout_seconds: float = 120.0
    llm_max_retries: int = 3
    llm_retry_base_delay: float = 1.5
    llm_max_output_tokens: int = 4096
    llm_temperature: float = 0.2

    # --- Execution limits (used from Phase 3 onward) ---
    max_parallel_agents: int = 3
    max_debug_retries: int = 3
    execution_timeout_seconds: int = 120

    # --- Execution sandbox (Phase 5) ---
    # auto: Docker if the daemon is reachable, else isolated host mode (needs per-project approval)
    sandbox_mode: Literal["auto", "docker", "host", "disabled"] = "auto"
    sandbox_docker_image: str = "devforge-runner:latest"
    sandbox_auto_approve_host: bool = False
    sandbox_memory_mb: int = 1536
    sandbox_cpu_seconds: int = 180
    sandbox_max_output_bytes: int = 200_000

    # --- Secret storage ---
    # Fernet key used to encrypt API keys saved via the Settings page. Generated on first run if missing.
    secret_key_file: Path = BASE_DIR / ".devforge_secret.key"

    @field_validator("cors_origins", mode="before")
    @classmethod
    def _split_origins(cls, v):
        if isinstance(v, str):
            return [o.strip() for o in v.split(",") if o.strip()]
        return v

    def ensure_directories(self) -> None:
        for d in (self.generated_projects_dir, self.knowledge_base_dir, self.logs_dir):
            Path(d).mkdir(parents=True, exist_ok=True)


@lru_cache
def get_settings() -> Settings:
    return Settings()
