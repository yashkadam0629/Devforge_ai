"""Orchestrator + scheduler tests."""
from __future__ import annotations

import asyncio
import time

import pytest
from pydantic import BaseModel
from sqlalchemy import select

from app.database.database import session_scope
from app.database.models import Project, ProjectStatus, Task, TaskStatus
from app.database.repositories import MemoryRepository
from app.orchestration import task_scheduler as sched
from app.orchestration.event_manager import EventManager
from app.orchestration.orchestrator import Orchestrator, RunOptions, recover_interrupted_runs
from app.orchestration.workflow_manager import DEFAULT_WORKFLOW, WorkflowNode, validate_workflow, workflow_tasks
from app.services.project_service import ProjectService
from tests import sample_outputs as S
from tests.fakes import RoutedProvider, make_llm

CORE = tuple(n for n in DEFAULT_WORKFLOW if n.agent_id in
             {"project_manager", "research", "architecture", "uiux", "database", "frontend", "backend"})


@pytest.fixture()
def project(client):
    with session_scope() as db:
        return ProjectService(db).create(name="Orchestrated", description="Build a simple task management application.",
                                         llm_provider="groq").id


def statuses(project_id):
    with session_scope() as db:
        return {t.agent_id: t.status for t in workflow_tasks(db, project_id)}


def project_row(project_id):
    with session_scope() as db:
        return db.get(Project, project_id)


class Out(BaseModel):
    value: str = "ok"
    missing_information: list = []


class FakeAgent:
    """Records timing; can fail N times or always."""

    log: list[tuple[str, str, float]] = []

    def __init__(self, agent_id, *, delay=0.05, fail_times=0, error=RuntimeError("boom")):
        self.agent_id, self.delay, self.fail_times, self.error = agent_id, delay, fail_times, error
        self.calls = 0

    async def run(self, ctx):
        self.calls += 1
        FakeAgent.log.append((self.agent_id, "start", time.perf_counter()))
        await asyncio.sleep(self.delay)
        FakeAgent.log.append((self.agent_id, "end", time.perf_counter()))
        if self.calls <= self.fail_times:
            raise self.error
        return Out()

    def summarize(self, out):
        return f"{self.agent_id} done"


def fake_orchestrator(agents: dict, workflow=CORE):
    return Orchestrator(events=EventManager(), agent_loader=lambda aid: agents[aid], workflow=workflow)


# ------------------------------------------------------------------ scheduler (pure)
def test_default_workflow_is_valid():
    assert validate_workflow() == []


def test_scheduler_ready_blocked_and_order():
    nodes = {n.agent_id: n for n in CORE}
    st = {n: TaskStatus.PENDING for n in nodes}
    assert sched.ready_nodes(nodes, st) == ["project_manager"]
    st.update(project_manager=TaskStatus.COMPLETED, research=TaskStatus.COMPLETED, architecture=TaskStatus.COMPLETED)
    assert set(sched.ready_nodes(nodes, st)) == {"uiux", "database"}
    st["database"] = TaskStatus.FAILED
    assert sched.nodes_to_block(nodes, st) == {"backend": "Blocked because database did not complete"}
    assert sched.progress(st) == pytest.approx(42.9)


def test_optional_failure_does_not_block():
    nodes = {"a": WorkflowNode("a", optional=True), "b": WorkflowNode("b", ("a",))}
    st = {"a": TaskStatus.FAILED, "b": TaskStatus.PENDING}
    assert sched.nodes_to_block(nodes, st) == {} and sched.ready_nodes(nodes, st) == ["b"]


def test_critical_path_first():
    nodes = {"a": WorkflowNode("a", priority=90), "b": WorkflowNode("b", priority=1), "c": WorkflowNode("c", ("a",))}
    assert sched.ready_nodes(nodes, {"a": TaskStatus.PENDING, "b": TaskStatus.PENDING, "c": TaskStatus.PENDING}) == ["a", "b"]


# ------------------------------------------------------------------ orchestrator
@pytest.mark.asyncio
async def test_real_core_agents_run_to_completion_with_report(project):
    provider = S.install_all(RoutedProvider())
    orch = Orchestrator(events=EventManager(), llm=make_llm(provider), workflow=CORE)
    await orch.start(project)
    await orch.wait(project, timeout=60)
    assert set(statuses(project).values()) == {TaskStatus.COMPLETED}
    p = project_row(project)
    assert p.status == ProjectStatus.COMPLETED and p.progress == 100
    report = (orch and __import__("pathlib").Path(p.workspace_path) / "documentation/DEVFORGE_REPORT.md").read_text()
    assert "| Backend Developer | completed |" in report and "LLM calls:" in report


@pytest.mark.asyncio
async def test_independent_nodes_run_in_parallel_and_dependencies_respected(project):
    FakeAgent.log = []
    agents = {n.agent_id: FakeAgent(n.agent_id, delay=0.1) for n in CORE}
    orch = fake_orchestrator(agents)
    await orch.start(project, RunOptions(max_parallel=3))
    await orch.wait(project, timeout=10)
    t = {(a, e): ts for a, e, ts in FakeAgent.log}
    assert t[("uiux", "start")] < t[("database", "end")] and t[("database", "start")] < t[("uiux", "end")]  # overlap
    assert t[("frontend", "start")] >= t[("uiux", "end")] and t[("backend", "start")] >= t[("database", "end")]
    assert t[("research", "start")] >= t[("project_manager", "end")]


@pytest.mark.asyncio
async def test_retry_then_block_dependents_but_continue_independent_work(project):
    agents = {n.agent_id: FakeAgent(n.agent_id, delay=0.01) for n in CORE}
    agents["uiux"] = FakeAgent("uiux", delay=0.01, fail_times=99)
    agents["research"] = FakeAgent("research", delay=0.01, fail_times=1)  # recovers on retry
    orch = fake_orchestrator(agents)
    await orch.start(project)
    await orch.wait(project, timeout=10)
    st = statuses(project)
    assert agents["research"].calls == 2 and st["research"] == TaskStatus.COMPLETED
    assert agents["uiux"].calls == 2 and st["uiux"] == TaskStatus.FAILED  # max_attempts = 2, never endless
    assert st["frontend"] == TaskStatus.BLOCKED
    assert st["database"] == st["backend"] == TaskStatus.COMPLETED  # independent branch finished
    assert project_row(project).status == ProjectStatus.FAILED
    with session_scope() as db:
        fe = next(t for t in workflow_tasks(db, project) if t.agent_id == "frontend")
        assert "uiux did not complete" in fe.error


@pytest.mark.asyncio
async def test_resume_retries_failed_nodes(project):
    agents = {n.agent_id: FakeAgent(n.agent_id, delay=0.01) for n in CORE}
    agents["backend"] = FakeAgent("backend", delay=0.01, fail_times=2)
    orch = fake_orchestrator(agents)
    await orch.start(project)
    await orch.wait(project, timeout=10)
    assert statuses(project)["backend"] == TaskStatus.FAILED
    await orch.resume(project)
    await orch.wait(project, timeout=10)
    assert statuses(project)["backend"] == TaskStatus.COMPLETED and project_row(project).status == ProjectStatus.COMPLETED
    assert agents["project_manager"].calls == 1  # completed work is not redone


@pytest.mark.asyncio
async def test_pause_lets_running_agents_finish_then_resume(project):
    agents = {n.agent_id: FakeAgent(n.agent_id, delay=0.15) for n in CORE}
    orch = fake_orchestrator(agents)
    await orch.start(project)
    await asyncio.sleep(0.05)
    await orch.pause(project)
    await orch.wait(project, timeout=10)
    st = statuses(project)
    assert st["project_manager"] == TaskStatus.COMPLETED and st["research"] == TaskStatus.PENDING
    assert project_row(project).status == ProjectStatus.PAUSED
    await orch.resume(project)
    await orch.wait(project, timeout=10)
    assert project_row(project).status == ProjectStatus.COMPLETED


@pytest.mark.asyncio
async def test_clarification_gate_waits_for_answers_and_passes_them_on(project):
    provider = S.install_all(RoutedProvider())
    orch = Orchestrator(events=EventManager(), llm=make_llm(provider), workflow=CORE)
    await orch.start(project, RunOptions(wait_for_clarifications=True))
    await orch.wait(project, timeout=30)
    assert project_row(project).status == ProjectStatus.AWAITING_APPROVAL
    with session_scope() as db:
        pm = next(t for t in workflow_tasks(db, project) if t.agent_id == "project_manager")
        assert pm.status == TaskStatus.AWAITING_APPROVAL
        question = pm.result["approval"]["questions"][0]["question"]
    assert statuses(project)["research"] == TaskStatus.PENDING
    await orch.approve(project, pm.id, approved=True, answers=[{"question": question, "answer": "Yes, optional due dates"}])
    await orch.wait(project, timeout=60)
    assert project_row(project).status == ProjectStatus.COMPLETED
    research_prompt = next(p for _, p in provider.calls if "Produce recommendations covering" in p)
    assert "Yes, optional due dates" in research_prompt


@pytest.mark.asyncio
async def test_architecture_rejection_reruns_with_feedback(project):
    provider = S.install_all(RoutedProvider())
    orch = Orchestrator(events=EventManager(), llm=make_llm(provider), workflow=CORE)
    await orch.start(project, RunOptions(approve_architecture=True))
    await orch.wait(project, timeout=30)
    with session_scope() as db:
        arch = next(t for t in workflow_tasks(db, project) if t.agent_id == "architecture")
        assert arch.status == TaskStatus.AWAITING_APPROVAL and arch.result["approval"]["summary"]["endpoints"]
    await orch.approve(project, arch.id, approved=False, comment="Use a separate categories module")
    await orch.wait(project, timeout=30)
    arch_prompts = [p for _, p in provider.calls if p.startswith("Design the architecture")]
    assert len(arch_prompts) == 2 and "Use a separate categories module" in arch_prompts[1]
    with session_scope() as db:  # second run waits for approval again
        arch = next(t for t in workflow_tasks(db, project) if t.agent_id == "architecture")
    await orch.approve(project, arch.id, approved=True)
    await orch.wait(project, timeout=60)
    assert project_row(project).status == ProjectStatus.COMPLETED


@pytest.mark.asyncio
async def test_unimplemented_agent_fails_honestly(project, monkeypatch):
    import dataclasses

    from app.orchestration import agent_registry
    wf = CORE + (WorkflowNode("deployment", ("backend",)),)
    agents = {n.agent_id: FakeAgent(n.agent_id, delay=0.0) for n in CORE}
    monkeypatch.setitem(agent_registry.AGENTS_BY_ID, "deployment",
                        dataclasses.replace(agent_registry.AGENTS_BY_ID["deployment"], implemented=False))
    orch = fake_orchestrator(agents, workflow=wf)
    await orch.start(project)
    await orch.wait(project, timeout=10)
    with session_scope() as db:
        dep = next(t for t in workflow_tasks(db, project) if t.agent_id == "deployment")
        assert dep.status == TaskStatus.FAILED and "not implemented" in dep.error


@pytest.mark.asyncio
async def test_double_start_rejected_and_restart_recovery(project):
    from app.utils.exceptions import ConflictError
    agents = {n.agent_id: FakeAgent(n.agent_id, delay=0.2) for n in CORE}
    orch = fake_orchestrator(agents)
    await orch.start(project)
    with pytest.raises(ConflictError):
        await orch.start(project)
    await asyncio.sleep(0.05)
    orch._drivers[project].cancel()  # simulate the process dying mid-run
    await asyncio.sleep(0.05)
    with session_scope() as db:
        db.get(Project, project).status = ProjectStatus.RUNNING
        for t in workflow_tasks(db, project):
            if t.agent_id == "project_manager":
                t.status = TaskStatus.RUNNING
    assert project in recover_interrupted_runs()
    assert project_row(project).status == ProjectStatus.PAUSED
    assert statuses(project)["project_manager"] == TaskStatus.PENDING


def test_api_start_workflow_and_approval_errors(client):
    p = client.post("/api/projects", json={"name": "Via API", "description": "Build a simple task management application."}).json()
    assert client.get(f"/api/projects/{p['id']}/workflow").json()["nodes"] == []
    assert client.post(f"/api/projects/{p['id']}/resume").status_code == 422
    assert client.post(f"/api/projects/{p['id']}/pause").status_code == 409
    r = client.post(f"/api/projects/{p['id']}/start", json={"wait_for_clarifications": True})
    assert r.status_code == 202
    for _ in range(50):
        wf = client.get(f"/api/projects/{p['id']}/workflow").json()
        if not wf["active"]:
            break
        time.sleep(0.05)
    nodes = {n["agent_id"]: n for n in wf["nodes"]}
    assert len(nodes) == len(DEFAULT_WORKFLOW)
    # No API key in tests: the Project Manager fails (twice), everything downstream is blocked
    assert nodes["project_manager"]["status"] == "failed" and "No API key" in nodes["project_manager"]["error"]
    assert nodes["deployment"]["status"] == "blocked" and wf["status"] == "failed"
    assert client.post(f"/api/projects/{p['id']}/approvals/{nodes['research']['task_id']}", json={}).status_code == 409
    plan_tasks = client.get(f"/api/projects/{p['id']}/tasks?kind=plan").json()
    assert plan_tasks == []


def test_waits_for_orders_without_requiring_success():
    nodes = {"t": WorkflowNode("t"), "d": WorkflowNode("d", (), waits_for=("t",)), "x": WorkflowNode("x", ("t",))}
    assert sched.ready_nodes(nodes, {"t": TaskStatus.RUNNING, "d": TaskStatus.PENDING, "x": TaskStatus.PENDING}) == []
    st = {"t": TaskStatus.FAILED, "d": TaskStatus.PENDING, "x": TaskStatus.PENDING}
    assert sched.nodes_to_block(nodes, st) == {"x": "Blocked because t did not complete"}
    assert sched.ready_nodes(nodes, st) == ["d"]  # runs after t finished, even though t failed
