"""BaseAgent: the common lifecycle every DevForge agent follows.

run()
 1. loads the outputs of the agents it depends on from persistent project memory
 2. records an AgentExecution row and emits `agent.started`
 3. calls the agent's own `execute()` (LLM calls go through the shared LLMService)
 4. stores the validated output in project memory (namespace `agent_outputs`)
 5. emits `agent.completed` / `agent.failed` and closes the execution record

Agents ask the model for structured output with `ask_structured()`, which validates the
JSON against a Pydantic contract AND the agent's own semantic checks, sending a repair
request (with the concrete problems) when either fails.
"""
from __future__ import annotations

import json
import logging
import time
from abc import ABC, abstractmethod
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Generic, TypeVar

from pydantic import BaseModel

from app.database.database import session_scope
from app.database.models import AgentExecution, Project, TaskStatus
from app.database.repositories import MemoryRepository
from app.orchestration.event_manager import EventManager, event_manager as default_event_manager
from app.services.file_manager import FileManager
from app.services.llm_service import CallContext, LLMService, get_llm_service
from app.utils.exceptions import DevForgeError, LLMResponseFormatError

logger = logging.getLogger(__name__)

OUTPUTS_NS = "agent_outputs"
OutT = TypeVar("OutT", bound=BaseModel)
M = TypeVar("M", bound=BaseModel)


class AgentError(DevForgeError):
    code = "agent_error"


class MissingDependencyError(AgentError):
    status_code = 409
    code = "missing_dependency"


class AgentValidationError(AgentError):
    status_code = 422
    code = "agent_output_invalid"


@dataclass
class AgentContext:
    project_id: str
    project_name: str
    workspace: Path
    provider: str | None
    model: str | None
    llm: LLMService
    events: EventManager
    files: FileManager
    original_request: dict = field(default_factory=dict)
    task_id: str | None = None

    @classmethod
    def for_project(cls, project_id: str, *, llm: LLMService | None = None,
                    events: EventManager | None = None, task_id: str | None = None) -> "AgentContext":
        with session_scope() as db:
            project = db.get(Project, project_id)
            if project is None:
                raise AgentError(f"Project {project_id} not found")
            req_mem = MemoryRepository(db).get_namespace(project_id, "requirements")
            original = dict(req_mem.get("original_request", {}))
            if req_mem.get("clarification_answers"):
                original["clarification_answers"] = req_mem["clarification_answers"]
            if req_mem.get("change_requests"):
                original["change_requests"] = req_mem["change_requests"]
            return cls(project_id=project.id, project_name=project.name, workspace=Path(project.workspace_path),
                       provider=project.llm_provider, model=project.llm_model, llm=llm or get_llm_service(),
                       events=events or default_event_manager, files=FileManager(project.id, project.workspace_path),
                       original_request=original, task_id=task_id)

    # --- memory helpers
    def get_output(self, agent_id: str) -> dict | None:
        with session_scope() as db:
            return MemoryRepository(db).get_namespace(self.project_id, OUTPUTS_NS).get(agent_id)

    def save_output(self, agent_id: str, value: dict) -> None:
        with session_scope() as db:
            MemoryRepository(db).set(self.project_id, OUTPUTS_NS, agent_id, value)

    def remember(self, namespace: str, key: str, value: Any) -> None:
        with session_scope() as db:
            MemoryRepository(db).set(self.project_id, namespace, key, value)

    def request_text(self) -> str:
        r = self.original_request
        parts = [f"Application name: {r.get('name') or self.project_name}", f"Description: {r.get('description', '')}"]
        if r.get("requirements"):
            parts.append(f"Detailed requirements: {r['requirements']}")
        if r.get("additional_instructions"):
            parts.append(f"Additional instructions from the user (always follow): {r['additional_instructions']}")
        for qa in r.get("clarification_answers", []):
            parts.append(f"Clarification — Q: {qa.get('question')} A: {qa.get('answer')}")
        for change in r.get("change_requests", []):
            parts.append(f"Later change request (already applied or being applied): {change}")
        parts.append(f"Backend language: {r.get('language', 'python')}; database: {r.get('database', 'sqlite')}; "
                     f"frontend: {r.get('frontend', 'html-css-vanilla-js')}")
        return "\n".join(parts)


class BaseAgent(ABC, Generic[OutT]):
    agent_id: str
    name: str
    description: str
    output_model: type[OutT]
    depends_on: tuple[str, ...] = ()
    #: dependency -> contract used to parse it from memory
    dependency_models: dict[str, type[BaseModel]] = {}
    system_prompt: str = ""
    semantic_repair_attempts: int = 2

    # ------------------------------------------------------------------ lifecycle
    async def run(self, ctx: AgentContext) -> OutT:
        deps = self.load_dependencies(ctx)
        execution_id = self._start_execution(ctx)
        t0 = time.perf_counter()
        await ctx.events.emit("agent.started", f"{self.name} Agent started.", project_id=ctx.project_id,
                              agent_id=self.agent_id, data={"execution_id": execution_id})
        try:
            result = await self.execute(ctx, deps)
            payload = result.model_dump(mode="json")
            ctx.save_output(self.agent_id, payload)
        except Exception as exc:
            duration = int((time.perf_counter() - t0) * 1000)
            message = exc.message if isinstance(exc, DevForgeError) else f"{type(exc).__name__}: {exc}"
            self._finish_execution(execution_id, TaskStatus.FAILED, None, message, duration)
            await ctx.events.emit("agent.failed", f"{self.name} Agent failed: {message[:300]}", level="error",
                                  project_id=ctx.project_id, agent_id=self.agent_id,
                                  data={"execution_id": execution_id, "error_type": type(exc).__name__})
            logger.exception("Agent %s failed for project %s", self.agent_id, ctx.project_id)
            if isinstance(exc, DevForgeError):
                raise
            raise AgentError(message) from exc

        duration = int((time.perf_counter() - t0) * 1000)
        self._finish_execution(execution_id, TaskStatus.COMPLETED, payload, None, duration)
        await ctx.events.emit("agent.completed", self.summarize(result), project_id=ctx.project_id,
                              agent_id=self.agent_id, data={"execution_id": execution_id, "duration_ms": duration})
        return result

    @abstractmethod
    async def execute(self, ctx: AgentContext, deps: dict[str, BaseModel]) -> OutT: ...

    def summarize(self, result: OutT) -> str:
        return f"{self.name} Agent completed."

    # ------------------------------------------------------------------ dependencies
    def load_dependencies(self, ctx: AgentContext) -> dict[str, BaseModel]:
        deps: dict[str, BaseModel] = {}
        missing = []
        for dep in self.depends_on:
            raw = ctx.get_output(dep)
            if raw is None:
                missing.append(dep)
                continue
            model = self.dependency_models.get(dep)
            deps[dep] = model.model_validate(raw) if model else raw
        if missing:
            raise MissingDependencyError(
                f"{self.name} needs output from: {', '.join(missing)}. Run those agents first.",
                details={"missing": missing})
        return deps

    # ------------------------------------------------------------------ LLM helpers
    def _call_ctx(self, ctx: AgentContext) -> CallContext:
        return CallContext(project_id=ctx.project_id, agent_id=self.agent_id)

    async def ask_structured(
        self,
        ctx: AgentContext,
        prompt: str,
        schema: type[M],
        *,
        check: Callable[[M], list[str]] | None = None,
        max_tokens: int | None = None,
    ) -> M:
        """Ask for JSON matching `schema`; enforce `check()` with up to N repair rounds."""
        current_prompt = prompt
        for attempt in range(self.semantic_repair_attempts + 1):
            resp = await ctx.llm.complete_json(current_prompt, schema, system=self.system_prompt,
                                               provider=ctx.provider, model=ctx.model, max_tokens=max_tokens,
                                               context=self._call_ctx(ctx))
            parsed: M = resp.parsed
            issues = check(parsed) if check else []
            if not issues:
                return parsed
            logger.warning("%s output failed semantic checks (attempt %d): %s", self.agent_id, attempt + 1, issues)
            await ctx.events.emit("agent.repairing", f"{self.name} Agent is correcting {len(issues)} issue(s) in its output.",
                                  level="warning", project_id=ctx.project_id, agent_id=self.agent_id,
                                  data={"issues": issues[:10]})
            current_prompt = (
                f"{prompt}\n\n---\nYour previous answer was:\n{json.dumps(parsed.model_dump(mode='json'))[:12000]}\n\n"
                "It has these problems:\n" + "\n".join(f"- {i}" for i in issues) +
                "\n\nReturn the complete corrected JSON object."
            )
        raise AgentValidationError(f"{self.name} output still invalid after repairs", details={"issues": issues})

    async def ask_text(self, ctx: AgentContext, prompt: str, *, system: str | None = None,
                       max_tokens: int | None = None, temperature: float | None = None) -> str:
        resp = await ctx.llm.complete(prompt, system=system or self.system_prompt, provider=ctx.provider,
                                      model=ctx.model, max_tokens=max_tokens, temperature=temperature,
                                      context=self._call_ctx(ctx))
        if resp.finish_reason and str(resp.finish_reason).lower() in {"length", "max_tokens", "finishreason.max_tokens"}:
            raise LLMResponseFormatError("Model output was truncated (max tokens reached)", provider=resp.provider)
        return resp.text

    # ------------------------------------------------------------------ execution records
    def _start_execution(self, ctx: AgentContext) -> str:
        with session_scope() as db:
            ex = AgentExecution(project_id=ctx.project_id, agent_id=self.agent_id, task_id=ctx.task_id,
                                status=TaskStatus.RUNNING, input_payload={"depends_on": list(self.depends_on)})
            db.add(ex)
            db.flush()
            return ex.id

    @staticmethod
    def _finish_execution(execution_id: str, status: TaskStatus, output: dict | None, error: str | None,
                          duration_ms: int) -> None:
        with session_scope() as db:
            ex = db.get(AgentExecution, execution_id)
            ex.status, ex.output_payload, ex.error = status, output, error
            ex.finished_at, ex.duration_ms = datetime.now(timezone.utc), duration_ms
