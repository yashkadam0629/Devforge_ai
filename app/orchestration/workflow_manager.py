"""Workflow definition and its persistence as `tasks` rows (kind="workflow").

The workflow is a DAG of agent nodes. Its state lives in the database, so a workflow
survives restarts and can be paused/resumed. The Memory and Supervisor agents are not
nodes: they run as orchestrator hooks around every node.
"""
from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.database.models import Task, TaskStatus
from app.orchestration.agent_registry import AGENTS_BY_ID


@dataclass(frozen=True)
class WorkflowNode:
    agent_id: str
    depends_on: tuple[str, ...] = ()
    optional: bool = False  # failure does not block dependents
    priority: int = 50  # lower = earlier when several are ready
    max_attempts: int = 2
    waits_for: tuple[str, ...] = ()  # ordering only: must have finished (in any state), need not succeed


DEFAULT_WORKFLOW: tuple[WorkflowNode, ...] = (
    WorkflowNode("project_manager", priority=1),
    WorkflowNode("research", ("project_manager",), priority=5),
    WorkflowNode("architecture", ("project_manager", "research"), priority=10),
    WorkflowNode("uiux", ("project_manager", "architecture"), priority=20),
    WorkflowNode("database", ("project_manager", "architecture"), priority=20),
    WorkflowNode("frontend", ("architecture", "uiux"), priority=30),
    WorkflowNode("backend", ("project_manager", "research", "architecture", "database"), priority=30),
    WorkflowNode("integration", ("frontend", "backend"), priority=40),
    WorkflowNode("dependency", ("backend",), priority=42),
    WorkflowNode("testing", ("integration", "dependency"), priority=45, max_attempts=1),
    WorkflowNode("code_review", ("integration",), optional=True, priority=50),
    WorkflowNode("security", ("integration", "dependency"), priority=50),
    WorkflowNode("performance", ("integration",), optional=True, priority=55),
    WorkflowNode("documentation", ("architecture", "backend", "integration"), priority=60,
                 waits_for=("testing", "security")),  # documents the final test/security status, even if they fail
    WorkflowNode("deployment", ("documentation", "dependency", "testing", "security"), priority=70),
)
NODES_BY_ID = {n.agent_id: n for n in DEFAULT_WORKFLOW}


def validate_workflow(nodes: tuple[WorkflowNode, ...] = DEFAULT_WORKFLOW) -> list[str]:
    ids = {n.agent_id for n in nodes}
    issues = []
    for n in nodes:
        if n.agent_id not in AGENTS_BY_ID:
            issues.append(f"Unknown agent {n.agent_id}")
        issues += [f"{n.agent_id} depends on unknown node {d}" for d in n.depends_on + n.waits_for if d not in ids]
    from app.agents.project_manager_agent import find_cycle

    if cycle := find_cycle({n.agent_id: list(n.depends_on) + list(n.waits_for) for n in nodes}):
        issues.append(f"Cycle: {cycle}")
    return issues


def workflow_tasks(db: Session, project_id: str) -> list[Task]:
    return list(db.scalars(select(Task).where(Task.project_id == project_id, Task.kind == "workflow")
                           .order_by(Task.priority, Task.created_at)).all())


def ensure_workflow(db: Session, project_id: str, nodes: tuple[WorkflowNode, ...] = DEFAULT_WORKFLOW) -> list[Task]:
    """Create workflow tasks once; later calls return the existing ones (adding any new nodes)."""
    existing = {t.agent_id: t for t in workflow_tasks(db, project_id)}
    for n in nodes:
        if n.agent_id not in existing:
            spec = AGENTS_BY_ID[n.agent_id]
            t = Task(project_id=project_id, agent_id=n.agent_id, kind="workflow", title=f"{spec.name} Agent",
                     description=spec.description, priority=n.priority, status=TaskStatus.PENDING,
                     depends_on=list(n.depends_on))
            db.add(t)
            existing[n.agent_id] = t
    db.flush()
    return workflow_tasks(db, project_id)


def reset_for_rerun(db: Session, project_id: str, *, include_completed: bool = False) -> None:
    """Make failed/blocked (optionally all) nodes runnable again."""
    for t in workflow_tasks(db, project_id):
        if include_completed or t.status in (TaskStatus.FAILED, TaskStatus.BLOCKED, TaskStatus.RUNNING):
            t.status, t.error, t.attempts = TaskStatus.PENDING, None, 0
