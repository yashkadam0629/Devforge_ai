"""Central orchestrator.

Drives a project's workflow DAG to completion:
- creates the workflow tasks once (unique per project) and keeps all state in the DB
- runs every node whose dependencies are satisfied, in critical-path order, with
  bounded parallelism (asyncio + semaphore)
- task states: pending, running, completed, failed, blocked, awaiting_approval
- retries a failed node within its attempt limit, then blocks its dependents while
  independent branches keep going
- human-in-the-loop gates (clarification questions, architecture approval) pause the
  workflow in `awaiting_approval` until the user answers
- pause / resume; interrupted runs are recovered as `paused` after a restart
- hooks let the Memory and Supervisor agents observe and steer every node
- writes a final project report when the workflow ends
"""
from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from dataclasses import asdict, dataclass
from typing import Any, Protocol

from pydantic import BaseModel

from app.agents.base_agent import AgentContext, MissingDependencyError
from app.config.settings import get_settings
from app.database.database import session_scope
from app.database.models import Project, ProjectStatus, Task, TaskStatus
from app.database.repositories import MemoryRepository
from app.orchestration import task_scheduler as sched
from app.orchestration.agent_registry import AGENTS_BY_ID, load_agent
from app.orchestration.event_manager import EventManager, event_manager as default_events
from app.orchestration.workflow_manager import DEFAULT_WORKFLOW, WorkflowNode, ensure_workflow, reset_for_rerun, \
    workflow_tasks
from app.security.sandbox import SandboxApprovalRequired
from app.services.llm_service import LLMService
from app.utils.exceptions import ConflictError, NotFoundError, ValidationError

logger = logging.getLogger(__name__)
WORKFLOW_NS = "workflow"


@dataclass
class RunOptions:
    wait_for_clarifications: bool = False
    approve_architecture: bool = False
    max_parallel: int | None = None


class OrchestratorHook(Protocol):
    async def before_node(self, orch: "Orchestrator", ctx: AgentContext, node: WorkflowNode) -> None: ...
    async def after_node(self, orch: "Orchestrator", ctx: AgentContext, node: WorkflowNode, output: Any) -> None: ...
    async def on_failure(self, orch: "Orchestrator", ctx: AgentContext, node: WorkflowNode, exc: Exception,
                         attempt: int) -> bool:
        """Return False to stop retrying."""
        ...


NodeHandler = Callable[["Orchestrator", AgentContext, Any], Awaitable[BaseModel]]
NON_RETRYABLE = (MissingDependencyError, ValidationError, NotFoundError)


class Orchestrator:
    def __init__(self, *, events: EventManager | None = None, llm: LLMService | None = None,
                 agent_loader: Callable[[str], Any] = load_agent,
                 workflow: tuple[WorkflowNode, ...] = DEFAULT_WORKFLOW):
        self.events = events or default_events
        self.llm = llm
        self.agent_loader = agent_loader
        self.workflow = workflow
        self.nodes = {n.agent_id: n for n in workflow}
        self.hooks: list[OrchestratorHook] = []
        self.node_handlers: dict[str, NodeHandler] = {}
        self._drivers: dict[str, asyncio.Task] = {}
        self._pause_requested: set[str] = set()

    # ------------------------------------------------------------------ public API
    def is_active(self, project_id: str) -> bool:
        t = self._drivers.get(project_id)
        return bool(t and not t.done())

    async def start(self, project_id: str, options: RunOptions | None = None, *, restart: bool = False) -> None:
        if self.is_active(project_id):
            raise ConflictError("The workflow is already running for this project")
        options = options or RunOptions()
        with session_scope() as db:
            project = db.get(Project, project_id)
            if project is None:
                raise NotFoundError(f"Project '{project_id}' not found")
            ensure_workflow(db, project_id, self.workflow)
            reset_for_rerun(db, project_id, include_completed=restart)
            MemoryRepository(db).set(project_id, WORKFLOW_NS, "options", asdict(options))
            project.status, project.current_stage = ProjectStatus.RUNNING, "starting"
        self._pause_requested.discard(project_id)
        await self.events.emit("workflow.started", "Development workflow started.", project_id=project_id,
                               data={"options": asdict(options), "restart": restart})
        self._launch(project_id, options)

    async def resume(self, project_id: str) -> None:
        if self.is_active(project_id):
            raise ConflictError("The workflow is already running")
        with session_scope() as db:
            project = db.get(Project, project_id)
            if project is None:
                raise NotFoundError(f"Project '{project_id}' not found")
            if not workflow_tasks(db, project_id):
                raise ValidationError("This project has no workflow yet; start it first")
            if any(t.status == TaskStatus.AWAITING_APPROVAL for t in workflow_tasks(db, project_id)):
                raise ConflictError("Answer the pending approval request before resuming")
            reset_for_rerun(db, project_id)  # retry failed/blocked nodes
            opts = RunOptions(**(MemoryRepository(db).get_namespace(project_id, WORKFLOW_NS).get("options") or {}))
            project.status = ProjectStatus.RUNNING
        self._pause_requested.discard(project_id)
        await self.events.emit("workflow.resumed", "Workflow resumed.", project_id=project_id)
        self._launch(project_id, opts)

    async def rerun_nodes(self, project_id: str, agent_ids: list[str]) -> list[str]:
        """Re-run specific nodes and everything downstream of them (e.g. tests after a change)."""
        if self.is_active(project_id):
            raise ConflictError("The workflow is already running")
        targets = set(agent_ids) & set(self.nodes)
        changed = True
        while changed:  # add downstream nodes
            changed = False
            for n in self.nodes.values():
                if n.agent_id not in targets and targets & (set(n.depends_on) | set(n.waits_for)):
                    targets.add(n.agent_id)
                    changed = True
        with session_scope() as db:
            tasks = workflow_tasks(db, project_id)
            if not tasks:
                raise ValidationError("This project has no workflow yet")
            for t in tasks:
                if t.agent_id in targets:
                    t.status, t.error, t.attempts = TaskStatus.PENDING, None, 0
            opts = RunOptions(**(MemoryRepository(db).get_namespace(project_id, WORKFLOW_NS).get("options") or {}))
            db.get(Project, project_id).status = ProjectStatus.RUNNING
        self._pause_requested.discard(project_id)
        await self.events.emit("workflow.rerun", f"Re-running {len(targets)} agent(s): {', '.join(sorted(targets))}.",
                               project_id=project_id)
        self._launch(project_id, opts)
        return sorted(targets)

    async def pause(self, project_id: str) -> None:
        if not self.is_active(project_id):
            raise ConflictError("The workflow is not running")
        self._pause_requested.add(project_id)
        await self.events.emit("workflow.pausing", "Pause requested: running agents will finish, no new ones start.",
                               project_id=project_id)

    async def approve(self, project_id: str, task_id: str, *, approved: bool, answers: list[dict] | None = None,
                      comment: str | None = None) -> dict:
        with session_scope() as db:
            task = db.get(Task, task_id)
            if task is None or task.project_id != project_id or task.kind != "workflow":
                raise NotFoundError("Approval request not found")
            if task.status != TaskStatus.AWAITING_APPROVAL:
                raise ConflictError("This task is not awaiting approval")
            approval = (task.result or {}).get("approval", {})
            mem = MemoryRepository(db)
            if approval.get("type") == "clarifications":
                given = {a.get("question"): a.get("answer") for a in (answers or []) if a.get("answer")}
                qa = [{"question": q["question"], "answer": given.get(q["question"]) or
                       f"(no answer — use default) {q['default_assumption']}"} for q in approval.get("questions", [])]
                mem.set(project_id, "requirements", "clarification_answers", qa)
                task.status = TaskStatus.COMPLETED
                outcome = "answers recorded"
            elif approval.get("type") == "sandbox_host":
                from app.services.execution_service import SANDBOX_NS

                mem.set(project_id, SANDBOX_NS, "host_approved", approved)
                mem.set(project_id, SANDBOX_NS, "host_declined", not approved)
                task.status, task.attempts = TaskStatus.PENDING, 0  # re-run: executes, or reports "skipped"
                outcome = "host execution approved" if approved else "host execution declined"
            elif approved:
                task.status = TaskStatus.COMPLETED
                outcome = "approved"
            else:
                changes = mem.get_namespace(project_id, "requirements").get("change_requests", [])
                changes.append(f"Reviewer rejected the {task.agent_id} output: {comment or 'no reason given'}")
                mem.set(project_id, "requirements", "change_requests", changes)
                task.status, task.attempts = TaskStatus.PENDING, 0
                outcome = "rejected; the agent will redo its work with the feedback"
            task.result = {**(task.result or {}), "approval": {**approval, "resolved": outcome, "comment": comment}}
        await self.events.emit("approval.resolved", f"Approval for {AGENTS_BY_ID[task.agent_id].name}: {outcome}.",
                               project_id=project_id, agent_id=task.agent_id)
        await self.resume(project_id)
        return {"task_id": task_id, "outcome": outcome}

    async def wait(self, project_id: str, timeout: float | None = None) -> None:
        t = self._drivers.get(project_id)
        if t:
            await asyncio.wait_for(asyncio.shield(t), timeout)

    # ------------------------------------------------------------------ driver
    def _launch(self, project_id: str, options: RunOptions) -> None:
        task = asyncio.create_task(self._drive(project_id, options), name=f"workflow:{project_id}")
        self._drivers[project_id] = task

    def _statuses(self, project_id: str) -> tuple[dict[str, TaskStatus], dict[str, str]]:
        with session_scope() as db:
            tasks = workflow_tasks(db, project_id)
            return {t.agent_id: t.status for t in tasks}, {t.agent_id: t.id for t in tasks}

    async def _drive(self, project_id: str, options: RunOptions) -> None:
        max_parallel = options.max_parallel or get_settings().max_parallel_agents
        running: dict[str, asyncio.Task] = {}
        try:
            while True:
                statuses, ids = self._statuses(project_id)
                for nid, reason in sched.nodes_to_block(self.nodes, statuses).items():
                    self._set_task(ids[nid], TaskStatus.BLOCKED, error=reason)
                    statuses[nid] = TaskStatus.BLOCKED
                    await self.events.emit("task.blocked", f"{AGENTS_BY_ID[nid].name} Agent blocked: {reason}.",
                                           level="warning", project_id=project_id, agent_id=nid)
                self._update_project(project_id, statuses, running)

                if project_id not in self._pause_requested:
                    for nid in sched.ready_nodes(self.nodes, statuses):
                        if nid in running or len(running) >= max_parallel:
                            continue
                        self._set_task(ids[nid], TaskStatus.RUNNING)
                        running[nid] = asyncio.create_task(self._run_node(project_id, ids[nid], self.nodes[nid], options))

                if not running:
                    await self._settle(project_id, statuses)
                    return
                done, _ = await asyncio.wait(running.values(), return_when=asyncio.FIRST_COMPLETED)
                for nid in [n for n, t in running.items() if t in done]:
                    running.pop(nid)
        except asyncio.CancelledError:
            for t in running.values():
                t.cancel()
            raise
        except Exception as exc:  # orchestrator bug or DB failure: never leave the project "running"
            logger.exception("Workflow driver crashed for %s", project_id)
            self._set_project(project_id, ProjectStatus.FAILED, stage="orchestrator error")
            await self.events.emit("workflow.failed", f"Orchestrator error: {exc}", level="error", project_id=project_id)

    async def _settle(self, project_id: str, statuses: dict[str, TaskStatus]) -> None:
        if project_id in self._pause_requested:
            self._pause_requested.discard(project_id)
            self._set_project(project_id, ProjectStatus.PAUSED, stage="paused")
            await self.events.emit("workflow.paused", "Workflow paused.", project_id=project_id)
            return
        waiting = [n for n, s in statuses.items() if s == TaskStatus.AWAITING_APPROVAL]
        if waiting:
            self._set_project(project_id, ProjectStatus.AWAITING_APPROVAL, stage=f"awaiting approval: {waiting[0]}")
            await self.events.emit("workflow.awaiting_approval",
                                   f"Waiting for your input on the {AGENTS_BY_ID[waiting[0]].name} Agent's output.",
                                   project_id=project_id, agent_id=waiting[0])
            return
        required_failed = [n for n, s in statuses.items() if s in sched.FAILED_LIKE and not self.nodes[n].optional]
        ok = not required_failed and sched.workflow_finished(statuses)
        self._set_project(project_id, ProjectStatus.COMPLETED if ok else ProjectStatus.FAILED,
                          stage="completed" if ok else "failed", progress=sched.progress(statuses))
        from app.orchestration.report import write_final_report

        try:
            path = write_final_report(project_id)
        except Exception:  # pragma: no cover - report must not mask the result
            logger.exception("Final report failed")
            path = None
        for hook in self.hooks:
            if hasattr(hook, "on_workflow_end"):
                await hook.on_workflow_end(self, project_id, ok)
        if ok:
            await self.events.emit("workflow.completed", "Application workflow completed successfully.",
                                   project_id=project_id, data={"report": path})
        else:
            await self.events.emit("workflow.failed", f"Workflow finished with unresolved failures: {', '.join(required_failed)}.",
                                   level="error", project_id=project_id, data={"failed": required_failed, "report": path})

    async def _run_node(self, project_id: str, task_id: str, node: WorkflowNode, options: RunOptions) -> None:
        name = AGENTS_BY_ID[node.agent_id].name
        spec = AGENTS_BY_ID[node.agent_id]
        if not spec.implemented:
            self._set_task(task_id, TaskStatus.FAILED, error=f"{name} Agent is not implemented yet (phase {spec.phase})")
            await self.events.emit("task.failed", f"{name} Agent is not implemented yet.", level="warning",
                                   project_id=project_id, agent_id=node.agent_id)
            return
        if node.optional and node.agent_id in self._disabled_agents():
            self._set_task(task_id, TaskStatus.BLOCKED, error="Disabled in Settings (optional agent)")
            await self.events.emit("task.skipped", f"{name} Agent skipped: disabled in Settings.",
                                   project_id=project_id, agent_id=node.agent_id)
            return
        attempt = 0
        while True:
            attempt += 1
            self._bump_attempts(task_id, attempt)
            ctx: AgentContext | None = None
            try:
                agent = self.agent_loader(node.agent_id)
                ctx = AgentContext.for_project(project_id, llm=self.llm, events=self.events, task_id=task_id)
                for hook in self.hooks:
                    await hook.before_node(self, ctx, node)
                handler = self.node_handlers.get(node.agent_id)
                output = await (handler(self, ctx, agent) if handler else agent.run(ctx))
                for hook in self.hooks:
                    await hook.after_node(self, ctx, node, output)
            except asyncio.CancelledError:
                self._set_task(task_id, TaskStatus.PENDING)
                raise
            except SandboxApprovalRequired as exc:
                gate = {"type": "sandbox_host", "message": exc.message, "details": exc.details}
                self._set_task(task_id, TaskStatus.AWAITING_APPROVAL, result={"approval": gate})
                await self.events.emit("approval.requested", f"{name} Agent needs approval to run code: {exc.message}",
                                       level="warning", project_id=project_id, agent_id=node.agent_id,
                                       data={"task_id": task_id, **gate})
                return
            except Exception as exc:  # noqa: BLE001
                message = getattr(exc, "message", None) or f"{type(exc).__name__}: {exc}"
                retry = attempt < node.max_attempts and not isinstance(exc, NON_RETRYABLE)
                for hook in self.hooks:
                    try:
                        if await hook.on_failure(self, ctx, node, exc, attempt) is False:
                            retry = False
                    except Exception:  # pragma: no cover
                        logger.exception("on_failure hook error")
                if retry:
                    await self.events.emit("task.retrying", f"Retrying {name} Agent (attempt {attempt + 1} of "
                                           f"{node.max_attempts}) after: {message[:200]}", level="warning",
                                           project_id=project_id, agent_id=node.agent_id)
                    continue
                self._set_task(task_id, TaskStatus.FAILED, error=message[:4000])
                return

            gate = self._approval_gate(node, output, options)
            if gate:
                self._set_task(task_id, TaskStatus.AWAITING_APPROVAL, result={"approval": gate})
                await self.events.emit("approval.requested", gate["message"], project_id=project_id,
                                       agent_id=node.agent_id, data={"task_id": task_id, **gate})
            else:
                self._set_task(task_id, TaskStatus.COMPLETED, result={"summary": agent.summarize(output)})
            return

    @staticmethod
    def _disabled_agents() -> set[str]:
        try:
            from app.services.settings_service import SettingsService

            return set(SettingsService.public_view().get("disabled_agents", []))
        except Exception:  # pragma: no cover - settings must never stop the workflow
            return set()

    @staticmethod
    def _approval_gate(node: WorkflowNode, output: Any, options: RunOptions) -> dict | None:
        if node.agent_id == "project_manager" and options.wait_for_clarifications and output.missing_information:
            return {"type": "clarifications", "message": f"The Project Manager has {len(output.missing_information)} "
                    "question(s) before development continues.",
                    "questions": [q.model_dump() for q in output.missing_information]}
        if node.agent_id == "architecture" and options.approve_architecture:
            return {"type": "architecture", "message": "Please review and approve the proposed architecture.",
                    "summary": {"overview": output.overview, "modules": [m.name for m in output.modules],
                                "endpoints": [e.key for e in output.api_endpoints]}}
        return None

    # ------------------------------------------------------------------ persistence helpers
    @staticmethod
    def _set_task(task_id: str, status: TaskStatus, *, error: str | None = None, result: dict | None = None) -> None:
        with session_scope() as db:
            t = db.get(Task, task_id)
            t.status = status
            t.error = error
            if result is not None:
                t.result = {**(t.result or {}), **result}

    @staticmethod
    def _bump_attempts(task_id: str, attempt: int) -> None:
        with session_scope() as db:
            db.get(Task, task_id).attempts = attempt

    @staticmethod
    def _set_project(project_id: str, status: ProjectStatus, *, stage: str | None = None,
                     progress: float | None = None) -> None:
        with session_scope() as db:
            p = db.get(Project, project_id)
            p.status = status
            if stage is not None:
                p.current_stage = stage
            if progress is not None:
                p.progress = progress

    @staticmethod
    def _update_project(project_id: str, statuses: dict[str, TaskStatus], running: dict) -> None:
        with session_scope() as db:
            p = db.get(Project, project_id)
            p.progress = sched.progress(statuses)
            active = [n for n, s in statuses.items() if s == TaskStatus.RUNNING]
            if active:
                p.current_stage = ", ".join(AGENTS_BY_ID[n].name for n in active)


def recover_interrupted_runs() -> list[str]:
    """Called at startup: anything left 'running' by a crash/restart becomes 'paused'."""
    recovered = []
    with session_scope() as db:
        for p in db.query(Project).filter(Project.status == ProjectStatus.RUNNING).all():
            for t in workflow_tasks(db, p.id):
                if t.status == TaskStatus.RUNNING:
                    t.status = TaskStatus.PENDING
            p.status, p.current_stage = ProjectStatus.PAUSED, "interrupted by restart — resume to continue"
            recovered.append(p.id)
    return recovered


_orchestrator: Orchestrator | None = None


def get_orchestrator() -> Orchestrator:
    global _orchestrator
    if _orchestrator is None:
        _orchestrator = Orchestrator()
        from app.orchestration.hooks import install_default_hooks
        from app.services.self_healing import testing_with_self_healing

        install_default_hooks(_orchestrator)
        _orchestrator.node_handlers["testing"] = testing_with_self_healing
    return _orchestrator


def set_orchestrator(orch: Orchestrator | None) -> None:
    global _orchestrator
    _orchestrator = orch
