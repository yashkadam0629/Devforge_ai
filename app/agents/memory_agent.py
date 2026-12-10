"""Memory Agent.

Maintains persistent, project-specific memory (database table `project_memory`, so it survives
restarts). Runs as an orchestrator hook around every node and records:
- original requirements (stored at project creation) and later change requests
- each agent's decisions (a compact summary of its output) and the full validated output
- generated files, completed and pending tasks
- errors with the attempt number, and debugging attempts (written by the Debugging agent)
`recall()` gives other components a compact project brief built only from stored memory.
Running the agent directly returns a snapshot of everything remembered.
"""
from __future__ import annotations

from datetime import datetime, timezone

from pydantic import BaseModel

from app.agents.base_agent import AgentContext, BaseAgent
from app.agents.contracts import MemorySnapshot
from app.database.database import session_scope
from app.database.models import ProjectMemory, TaskStatus
from app.database.repositories import MemoryRepository
from app.orchestration.agent_registry import AGENTS_BY_ID

DECISION_KEYS = {
    "project_manager": lambda o: {"app_type": o.get("app_type"), "requirements": len(o.get("functional_requirements", [])),
                                  "assumptions": o.get("assumptions", [])[:5]},
    "research": lambda o: {r["category"]: r["choice"] for r in o.get("recommendations", [])},
    "architecture": lambda o: {"style": o.get("style"), "modules": [m["name"] for m in o.get("modules", [])],
                               "endpoints": len(o.get("api_endpoints", [])), "auth": o.get("auth_strategy")},
    "uiux": lambda o: {"pages": [p["id"] for p in o.get("pages", [])], "primary": o.get("palette", {}).get("primary")},
    "database": lambda o: {"tables": [t["name"] for t in o.get("design", {}).get("tables", [])]},
    "frontend": lambda o: {"files": len(o.get("files", [])), "issues": len(o.get("issues", []))},
    "backend": lambda o: {"files": len(o.get("files", [])), "coverage": sum(o.get("endpoint_coverage", {}).values())},
    "testing": lambda o: {k: o.get(k) for k in ("total", "passed", "failed", "bugs_identified", "bugs_resolved")},
    "security": lambda o: {"passed": o.get("passed"), "findings": len(o.get("findings", []))},
}


class MemoryAgent(BaseAgent[MemorySnapshot]):
    agent_id = "memory"
    name = "Memory"
    description = AGENTS_BY_ID["memory"].description
    output_model = MemorySnapshot

    # ------------------------------------------------------------------ hook interface
    async def before_node(self, orch, ctx: AgentContext, node) -> None:
        self._sync_tasks(ctx.project_id)

    async def after_node(self, orch, ctx: AgentContext, node, output) -> None:
        raw = output.model_dump(mode="json") if hasattr(output, "model_dump") else {}
        summarise = DECISION_KEYS.get(node.agent_id)
        decision = {"agent": node.agent_id, "at": datetime.now(timezone.utc).isoformat(),
                    "summary": summarise(raw) if summarise else {}}
        with session_scope() as db:
            mem = MemoryRepository(db)
            mem.set(ctx.project_id, "decisions", node.agent_id, decision)
            mem.set(ctx.project_id, "files", "generated", ctx.files.list_files())
        self._sync_tasks(ctx.project_id)

    async def on_failure(self, orch, ctx, node, exc, attempt) -> bool:
        if ctx is None:
            return True
        with session_scope() as db:
            mem = MemoryRepository(db)
            errors = mem.get_namespace(ctx.project_id, "errors").get("log", [])
            errors.append({"agent": node.agent_id, "attempt": attempt, "error": getattr(exc, "message", str(exc))[:1000],
                           "type": type(exc).__name__, "at": datetime.now(timezone.utc).isoformat()})
            mem.set(ctx.project_id, "errors", "log", errors[-200:])
        return True

    async def on_workflow_end(self, orch, project_id: str, ok: bool) -> None:
        self._sync_tasks(project_id)

    @staticmethod
    def _sync_tasks(project_id: str) -> None:
        from app.orchestration.workflow_manager import workflow_tasks

        with session_scope() as db:
            tasks = workflow_tasks(db, project_id)
            mem = MemoryRepository(db)
            mem.set(project_id, "tasks", "completed", [t.agent_id for t in tasks if t.status == TaskStatus.COMPLETED])
            mem.set(project_id, "tasks", "pending", [t.agent_id for t in tasks if t.status != TaskStatus.COMPLETED])

    # ------------------------------------------------------------------ recall
    @staticmethod
    def recall(project_id: str) -> str:
        with session_scope() as db:
            mem = MemoryRepository(db)
            req = mem.get_namespace(project_id, "requirements")
            decisions = mem.get_namespace(project_id, "decisions")
            errors = mem.get_namespace(project_id, "errors").get("log", [])
        lines = [f"Original request: {req.get('original_request', {}).get('description', '')}"]
        lines += [f"Change: {c}" for c in req.get("change_requests", [])]
        lines += [f"{d['agent']} decided: {d['summary']}" for d in decisions.values()]
        lines += [f"Past error in {e['agent']}: {e['error'][:200]}" for e in errors[-5:]]
        return "\n".join(lines)

    async def execute(self, ctx: AgentContext, deps: dict[str, BaseModel]) -> MemorySnapshot:
        with session_scope() as db:
            rows = db.query(ProjectMemory).filter(ProjectMemory.project_id == ctx.project_id).all()
            counts: dict[str, int] = {}
            for r in rows:
                counts[r.namespace] = counts.get(r.namespace, 0) + 1
            mem = MemoryRepository(db)
            decisions = list(mem.get_namespace(ctx.project_id, "decisions").values())
            tasks = mem.get_namespace(ctx.project_id, "tasks")
            errors = mem.get_namespace(ctx.project_id, "errors").get("log", [])
            debug = mem.get_namespace(ctx.project_id, "debugging").get("signatures", {})
        return MemorySnapshot(namespaces=counts, decisions=decisions, files=len(ctx.files.list_files()),
                              completed_tasks=tasks.get("completed", []), pending_tasks=tasks.get("pending", []),
                              errors=errors[-20:], debugging_attempts=sum(v.get("attempts", 0) for v in debug.values()))

    def summarize(self, result: MemorySnapshot) -> str:
        return f"Memory: {sum(result.namespaces.values())} entries across {len(result.namespaces)} namespaces."
