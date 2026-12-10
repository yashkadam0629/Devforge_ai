"""Request/response models for the REST API."""
from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.config.llm_config import SUPPORTED_PROVIDERS

Provider = Literal["groq", "openai", "anthropic", "gemini"]


class ProjectCreate(BaseModel):
    name: str = Field(min_length=2, max_length=120)
    description: str = Field(min_length=10, max_length=20_000)
    requirements: str | None = Field(default=None, max_length=50_000)
    additional_instructions: str | None = Field(default=None, max_length=10_000)
    language: Literal["python"] = "python"
    database_choice: Literal["sqlite", "postgresql"] = "sqlite"
    frontend_choice: str = Field(default="html-css-vanilla-js", max_length=60)
    llm_provider: Provider | None = None
    llm_model: str | None = Field(default=None, max_length=120)

    @field_validator("name", "description")
    @classmethod
    def _strip(cls, v: str) -> str:
        v = v.strip()
        if not v:
            raise ValueError("must not be blank")
        return v


class ProjectOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: str
    slug: str
    name: str
    description: str
    requirements: str | None
    additional_instructions: str | None
    language: str
    database_choice: str
    frontend_choice: str
    llm_provider: str
    llm_model: str | None
    status: str
    current_stage: str | None
    progress: float
    created_at: datetime
    updated_at: datetime


class TaskOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: str
    agent_id: str | None
    kind: str
    title: str
    status: str
    priority: int
    depends_on: list
    attempts: int
    error: str | None
    result: dict | None = None
    created_at: datetime
    updated_at: datetime


class ActivityOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    project_id: str | None
    agent_id: str | None
    event_type: str
    level: str
    message: str
    data: dict | None
    created_at: datetime


class AgentOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: str
    name: str
    description: str
    module: str
    phase: int
    implemented: bool
    enabled: bool


class SettingsUpdate(BaseModel):
    default_provider: Provider | None = None
    api_keys: dict[str, str | None] | None = None
    models: dict[str, str] | None = None
    default_language: Literal["python"] | None = None
    default_database: Literal["sqlite", "postgresql"] | None = None
    max_parallel_agents: int | None = Field(default=None, ge=1, le=16)
    max_debug_retries: int | None = Field(default=None, ge=0, le=10)
    execution_timeout_seconds: int | None = Field(default=None, ge=10, le=3600)
    disabled_agents: list[str] | None = None

    @field_validator("api_keys", "models")
    @classmethod
    def _known(cls, v):
        if v:
            unknown = set(v) - set(SUPPORTED_PROVIDERS)
            if unknown:
                raise ValueError(f"unknown providers: {sorted(unknown)}")
        return v


class LLMTestRequest(BaseModel):
    provider: Provider | None = None
    model: str | None = None
    prompt: str = Field(default="Reply with the single word: ready", max_length=2000)


class LLMTestResponse(BaseModel):
    ok: bool
    provider: str
    model: str
    text: str
    input_tokens: int | None
    output_tokens: int | None
    latency_ms: int
    estimated_cost_usd: float | None


class ErrorBody(BaseModel):
    error: str
    message: str
    details: dict[str, Any] = {}


class StartRequest(BaseModel):
    wait_for_clarifications: bool = False
    approve_architecture: bool = False
    restart: bool = Field(default=False, description="Re-run every agent, including completed ones")
    max_parallel: int | None = Field(default=None, ge=1, le=16)


class ApprovalRequest(BaseModel):
    approved: bool = True
    answers: list[dict[str, str]] | None = Field(default=None, description='[{"question": ..., "answer": ...}]')
    comment: str | None = Field(default=None, max_length=4000)


class ModifyRequest(BaseModel):
    request: str = Field(min_length=5, max_length=5000)
    auto_apply: bool = Field(default=True, description="Apply immediately unless the plan needs approval")


class RegenerateRequest(BaseModel):
    path: str = Field(min_length=1, max_length=400)
    instructions: str = Field(min_length=3, max_length=5000)


class CheckpointRequest(BaseModel):
    label: str = Field(min_length=1, max_length=200)
