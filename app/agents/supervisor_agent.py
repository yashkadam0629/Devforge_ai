"""Supervisor Agent.

Runs as an orchestrator hook around every node:
- before a node: verifies that the outputs it depends on exist (workflow consistency) and acquires
  file locks for the paths the agent owns, so concurrently running agents cannot overwrite each other
- after a node: validates the output beyond its schema (e.g. code generation with invalid files,
  failed integration) and escalates problems; releases locks
- on failure: decides whether a retry can help (rate limits, timeouts, invalid model output) or not
  (missing/invalid API key, bad request, policy gates such as failing security or tests, missing
  dependencies) and records the decision; escalates unrecoverable failures
- at the end: checks every completed node has a stored output and every file it reported exists
Running the agent directly performs the end-of-workflow consistency check on demand.
"""
from __future__ import annotations

from datetime import datetime, timezone

from pydantic import BaseModel

from app.agents.base_agent import AgentContext, AgentValidationError, BaseAgent, MissingDependencyError
from app.agents.contracts import SupervisorReport
from app.database.database import session_scope
from app.database.models import TaskStatus
from app.database.repositories import MemoryRepository
from app.orchestration.agent_registry import AGENTS_BY_ID
from app.services.file_manager import file_locks
from app.utils.exceptions import (LLMAuthenticationError, LLMBadRequestError, LLMNotConfiguredError, LLMRateLimitError,
                                  LLMResponseFormatError, LLMTimeoutError, LLMProviderError)

WRITE_SCOPES = {
    "database": ["backend/app/models.py", "backend/app/database.py", "database/"],
    "frontend": ["frontend/"],
    "backend": ["backend/app/", "requirements.txt"],
    "integration": ["frontend/js/", "backend/app/main.py"],
    "testing": ["tests/"],
    "dependency": ["requirements.txt", "requirements-dev.txt"],
    "documentation": ["documentation/", "README.md"],
    "deployment": ["deployment/", "Dockerfile", "docker-compose.yml", ".env.example", ".dockerignore"],
}
NO_RETRY = (LLMAuthenticationError, LLMNotConfiguredError, LLMBadRequestError, MissingDependencyError)
POLICY_FAILURES = {"security_failed", "tests_failing"}
RETRYABLE = (LLMRateLimitError, LLMTimeoutError, LLMProviderError, LLMResponseFormatError, AgentValidationError)


class SupervisorAgent(BaseAgent[SupervisorReport]):
    agent_id = "supervisor"
    name = "Supervisor"
    description = AGENTS_BY_ID["supervisor"].description
    output_model = SupervisorReport

    # ------------------------------------------------------------------ hook interface
    async def before_node(self, orch, ctx: AgentContext, node) -> None:
        missing = [d for d in node.depends_on if ctx.get_output(d) is None and not orch.nodes[d].optional]
        if missing:
            raise MissingDependencyError(f"Supervisor: {node.agent_id} cannot start, no stored output from {missing}")
        clashes = file_locks.acquire(ctx.project_id, node.agent_id, WRITE_SCOPES.get(node.agent_id, []))
        if clashes:
            await self._escalate(ctx.project_id, node.agent_id, f"File lock conflict: {clashes}")
            raise MissingDependencyError(f"Supervisor: {node.agent_id} must wait — it would write files another "
                                         f"running agent owns: {clashes}")

    async def after_node(self, orch, ctx: AgentContext, node, output) -> None:
        file_locks.release(ctx.project_id, node.agent_id)
        data = output.model_dump(mode="json") if hasattr(output, "model_dump") else {}
        files = data.get("files") or []
        invalid = [f["path"] for f in files if isinstance(f, dict) and not f.get("valid", True)]
        if files and len(invalid) > len(files) / 2:
            await self._escalate(ctx.project_id, node.agent_id, f"More than half of the generated files are invalid: {invalid[:10]}")
        elif invalid:
            await ctx.events.emit("supervisor.warning", f"Supervisor: {len(invalid)} file(s) from {AGENTS_BY_ID[node.agent_id].name} "
                                  "have validation issues and will be checked by testing.", level="warning",
                                  project_id=ctx.project_id, agent_id="supervisor", data={"files": invalid})
        if node.agent_id == "integration" and data.get("ok") is False:
            await self._escalate(ctx.project_id, node.agent_id, "Integration found blocking problems; testing will verify")

    async def on_failure(self, orch, ctx, node, exc, attempt) -> bool:
        project_id = ctx.project_id if ctx else None
        file_locks.release(project_id, node.agent_id) if project_id else None
        code = getattr(exc, "code", "")
        if isinstance(exc, NO_RETRY) or code in POLICY_FAILURES:
            decision, retry = "not retried: retrying cannot fix this", False
        elif isinstance(exc, RETRYABLE):
            decision, retry = "retry allowed (transient or repairable)", True
        else:
            decision, retry = "retry allowed (unexpected error)", True
        if project_id:
            with session_scope() as db:
                mem = MemoryRepository(db)
                log = mem.get_namespace(project_id, "supervisor").get("decisions", [])
                log.append({"agent": node.agent_id, "attempt": attempt, "error": type(exc).__name__,
                            "decision": decision, "at": datetime.now(timezone.utc).isoformat()})
                mem.set(project_id, "supervisor", "decisions", log[-200:])
            if not retry or attempt >= node.max_attempts:
                await self._escalate(project_id, node.agent_id, f"{type(exc).__name__}: "
                                     f"{getattr(exc, 'message', str(exc))[:300]} ({decision})")
        return retry

    async def on_workflow_end(self, orch, project_id: str, ok: bool) -> None:
        ctx = AgentContext.for_project(project_id, events=orch.events)
        report = self.consistency(ctx)
        if not report.consistent:
            for c in report.checks:
                if not c["ok"]:
                    await self._escalate(project_id, "supervisor", c["detail"])

    # ------------------------------------------------------------------ consistency
    def consistency(self, ctx: AgentContext) -> SupervisorReport:
        from app.orchestration.workflow_manager import workflow_tasks

        checks = []
        with session_scope() as db:
            tasks = workflow_tasks(db, ctx.project_id)
            escalations = MemoryRepository(db).get_namespace(ctx.project_id, "supervisor").get("escalations", [])
        existing = set(ctx.files.list_files())
        for t in tasks:
            if t.status != TaskStatus.COMPLETED:
                continue
            out = ctx.get_output(t.agent_id)
            checks.append({"check": f"{t.agent_id} output stored", "ok": out is not None,
                           "detail": f"{t.agent_id} is completed but has no stored output"})
            for f in (out or {}).get("files", []) if isinstance(out, dict) else []:
                if isinstance(f, dict) and f.get("path") and f["path"] not in existing:
                    checks.append({"check": f"{f['path']} exists", "ok": False,
                                   "detail": f"{t.agent_id} reported {f['path']} but it is not on disk"})
        return SupervisorReport(consistent=all(c["ok"] for c in checks), checks=checks, escalations=escalations)

    async def _escalate(self, project_id: str, agent_id: str, detail: str) -> None:
        with session_scope() as db:
            mem = MemoryRepository(db)
            esc = mem.get_namespace(project_id, "supervisor").get("escalations", [])
            esc.append({"agent": agent_id, "detail": detail, "at": datetime.now(timezone.utc).isoformat()})
            mem.set(project_id, "supervisor", "escalations", esc[-200:])
        from app.orchestration.event_manager import event_manager

        await event_manager.emit("supervisor.escalation", f"Supervisor escalated an issue in "
                                 f"{AGENTS_BY_ID.get(agent_id).name if agent_id in AGENTS_BY_ID else agent_id}: {detail[:300]}",
                                 level="error", project_id=project_id, agent_id="supervisor")

    async def execute(self, ctx: AgentContext, deps: dict[str, BaseModel]) -> SupervisorReport:
        return self.consistency(ctx)

    def summarize(self, result: SupervisorReport) -> str:
        bad = sum(not c["ok"] for c in result.checks)
        return f"Supervisor: {'consistent' if result.consistent else f'{bad} inconsistency(ies)'}; {len(result.escalations)} escalation(s)."
