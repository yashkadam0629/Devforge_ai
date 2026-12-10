"""Phase 2 agent tests: each agent runs its real code path against the real LLMService,
with a scripted provider standing in for the remote model."""
from __future__ import annotations

import copy
import json

import pytest
from sqlalchemy import select

from app.agents.base_agent import AgentContext, AgentValidationError, MissingDependencyError
from app.agents.backend_agent import BackendAgent
from app.agents.database_agent import DatabaseAgent
from app.agents.frontend_agent import FrontendAgent
from app.agents.project_manager_agent import ProjectManagerAgent
from app.agents.research_agent import ResearchAgent
from app.agents.architecture_agent import ArchitectureAgent
from app.agents.uiux_agent import UIUXAgent
from app.database.database import session_scope
from app.database.models import ActivityLog, AgentExecution, GeneratedFile, LLMUsage, Task, TaskStatus
from app.orchestration.event_manager import EventManager
from app.rag.retriever import BM25Retriever
from app.services.project_service import ProjectService
from tests import sample_outputs as S
from tests.fakes import RoutedProvider, make_llm

pytestmark = pytest.mark.asyncio


@pytest.fixture()
def project(client):  # `client` runs app startup (tables + agent catalogue)
    with session_scope() as db:
        p = ProjectService(db).create(name="Task Manager", description="Build a simple task management application.",
                                      llm_provider="groq")
        return p.id


def ctx_for(project_id, provider):
    return AgentContext.for_project(project_id, llm=make_llm(provider), events=EventManager())


async def run_until(project_id, provider, *agents):
    out = {}
    for agent in agents:
        out[agent.agent_id] = await agent.run(ctx_for(project_id, provider))
    return out


def core_agents():
    return [ProjectManagerAgent(), ResearchAgent(), ArchitectureAgent(), UIUXAgent(), DatabaseAgent(),
            FrontendAgent(), BackendAgent()]


# ------------------------------------------------------------------ full pipeline
async def test_full_core_pipeline_generates_a_consistent_project(project, tmp_root):
    provider = S.install_all(RoutedProvider())
    out = await run_until(project, provider, *core_agents())

    # Project Manager persisted the plan as tasks with resolved dependencies
    with session_scope() as db:
        tasks = db.scalars(select(Task).where(Task.project_id == project)).all()
        assert len(tasks) == 8 and all(t.status == TaskStatus.PENDING for t in tasks)
        by_plan = {t.result["plan_id"]: t for t in tasks}
        assert by_plan["T7"].depends_on == [by_plan["T5"].id, by_plan["T6"].id]

    # Research: fabricated citation S99 removed, verified only where evidence exists
    research = out["research"]
    fastapi = next(r for r in research.recommendations if r.choice == "FastAPI")
    assert fastapi.citations == ["S1"] and fastapi.verified
    assert not next(r for r in research.recommendations if r.choice == "SQLite").verified
    assert research.sources and "removed" in research.unverified_note

    # Database: models rendered + verified, broken example query dropped
    db_out = out["database"]
    assert [q.name for q in db_out.design.example_queries] == ["list_tasks"]
    assert any("broken" in n for n in db_out.design.notes)

    # Frontend + backend files exist on disk and are valid
    files = ctx_for(project, provider).files
    listed = set(files.list_files())
    assert set(S.FRONTEND_FILES) <= listed and set(S.BACKEND_FILES) <= listed
    assert {"backend/app/models.py", "backend/app/database.py", "requirements.txt",
            "database/migrations/0001_initial.sqlite.sql", "database/migrations/0001_initial.postgresql.sql"} <= listed
    assert all(f.valid for f in out["frontend"].files), out["frontend"].issues
    assert all(f.valid for f in out["backend"].files), out["backend"].issues
    assert all(out["backend"].endpoint_coverage.values())
    assert "```" not in files.read("backend/app/main.py")  # code fences stripped
    assert "fastapi" in files.read("requirements.txt")

    # Every agent left a completed execution record and real usage rows
    with session_scope() as db:
        statuses = {e.agent_id: e.status for e in db.scalars(select(AgentExecution).where(AgentExecution.project_id == project))}
        assert set(statuses.values()) == {TaskStatus.COMPLETED} and len(statuses) == 7
        usage = db.scalars(select(LLMUsage).where(LLMUsage.project_id == project)).all()
        assert usage and {u.agent_id for u in usage} == set(statuses)
        events = [a.event_type for a in db.scalars(select(ActivityLog).where(ActivityLog.project_id == project))]
        assert events.count("agent.completed") == 7 and "file.generated" in events


async def test_generated_backend_actually_serves_the_api(project, tmp_path):
    """Import the generated app in a subprocess (our own canned code) to prove the pieces fit together."""
    import subprocess
    import sys
    provider = S.install_all(RoutedProvider())
    await run_until(project, provider, *core_agents())
    ws = ctx_for(project, provider).workspace
    script = (
        "import sys; sys.path.insert(0, 'backend');"
        "import os; os.environ['DATABASE_URL']='sqlite:///" + str(tmp_path / "t.db") + "';"
        "from fastapi.testclient import TestClient; from app.main import app\n"
        "with TestClient(app) as c:\n"
        "    r=c.post('/api/tasks', json={'title':'Write tests'}); assert r.status_code==201, r.text\n"
        "    tid=r.json()['id']; assert c.patch(f'/api/tasks/{tid}', json={'done':True}).json()['done'] is True\n"
        "    assert len(c.get('/api/tasks').json())==1; assert c.delete(f'/api/tasks/{tid}').status_code==204\n"
        "    assert 'task-list' in c.get('/').text\n"
        "print('ok')")
    proc = subprocess.run([sys.executable, "-c", script], cwd=ws, capture_output=True, text=True, timeout=60)
    assert proc.returncode == 0 and "ok" in proc.stdout, proc.stderr


# ------------------------------------------------------------------ repairs & validation
async def test_project_manager_repairs_unknown_agent_and_cycle(project):
    bad = copy.deepcopy(S.REQUIREMENTS)
    bad["tasks"][0]["agent_id"] = "wizard"
    bad["tasks"][1]["depends_on"] = ["T3"]
    bad["tasks"][2]["depends_on"] = ["T2"]
    provider = RoutedProvider().on("Analyse this application request", bad, S.REQUIREMENTS)
    spec = await ProjectManagerAgent().run(ctx_for(project, provider))
    assert len(spec.tasks) == 8
    repair_prompt = provider.calls[1][1]
    assert "unknown agent_id 'wizard'" in repair_prompt and "Dependency cycle" in repair_prompt


async def test_project_manager_gives_up_after_repairs(project):
    bad = copy.deepcopy(S.REQUIREMENTS)
    bad["tasks"][0]["agent_id"] = "wizard"
    provider = RoutedProvider().on("Analyse this application request", bad)
    with pytest.raises(AgentValidationError):
        await ProjectManagerAgent().run(ctx_for(project, provider))
    with session_scope() as db:
        ex = db.scalars(select(AgentExecution).where(AgentExecution.project_id == project)).one()
        assert ex.status == TaskStatus.FAILED and "still invalid" in ex.error
        failed = db.scalars(select(ActivityLog).where(ActivityLog.project_id == project,
                                                      ActivityLog.event_type == "agent.failed")).all()
        assert failed


async def test_missing_dependency_is_reported_before_any_llm_call(project):
    provider = RoutedProvider()
    with pytest.raises(MissingDependencyError) as exc:
        await ResearchAgent().run(ctx_for(project, provider))
    assert "project_manager" in exc.value.message and provider.calls == []


async def test_research_rejects_react_frontend(project):
    provider = S.install_all(RoutedProvider())
    await ProjectManagerAgent().run(ctx_for(project, provider))
    react = copy.deepcopy(S.RESEARCH)
    react["recommendations"][2]["choice"] = "React with Vite"
    provider.routes = [r for r in provider.routes if not r[0]("", "Produce recommendations covering")]
    provider.on("Produce recommendations covering", react, S.RESEARCH)
    report = await ResearchAgent().run(ctx_for(project, provider))
    assert report.recommendations[2].choice.startswith("HTML")
    assert "plain HTML, CSS and vanilla JavaScript" in provider.calls[-1][1]


async def test_research_with_empty_knowledge_base_is_marked_unverified(project, tmp_path):
    provider = S.install_all(RoutedProvider())
    await ProjectManagerAgent().run(ctx_for(project, provider))
    report = await ResearchAgent(retriever=BM25Retriever([])).run(ctx_for(project, provider))
    assert not any(r.verified for r in report.recommendations)
    assert all(r.citations == [] for r in report.recommendations)
    assert "No relevant knowledge-base documents" in report.unverified_note


async def test_architecture_and_ui_checks_trigger_repairs(project):
    bad_arch = copy.deepcopy(S.ARCHITECTURE)
    bad_arch["api_endpoints"][0]["path"] = "/tasks"
    bad_arch["api_endpoints"][1]["module"] = "ghost"
    bad_ui = copy.deepcopy(S.UI)
    bad_ui["palette"]["text"] = "#1e293b"  # unreadable on the dark background
    bad_ui["pages"][0]["api_endpoints"].append("GET /api/users")
    provider = S.install_all(RoutedProvider())
    provider.routes.insert(0, (lambda s, p: p.startswith("Design the architecture") and "previous answer" not in p, [bad_arch]))
    provider.routes.insert(0, (lambda s, p: p.startswith("Design the UI") and "previous answer" not in p, [bad_ui]))
    await run_until(project, provider, ProjectManagerAgent(), ResearchAgent(), ArchitectureAgent(), UIUXAgent())
    prompts = [p for _, p in provider.calls if "previous answer" in p]
    assert any("must start with /api/" in p and "unknown module 'ghost'" in p for p in prompts)
    assert any("Contrast of text" in p and "GET /api/users" in p for p in prompts)


async def test_frontend_repairs_framework_usage_and_broken_links(project):
    files = dict(S.FRONTEND_FILES)
    react_js = "import React from 'react';\n" + S.TASKS_JS
    broken_html = S.INDEX_HTML.replace("js/pages/tasks.js", "js/pages/missing.js")
    calls = {"js": 0, "html": 0}

    def responder(_s, prompt):
        path = prompt.split()[3]
        if path == "frontend/js/pages/tasks.js":
            calls["js"] += 1
            return react_js if calls["js"] == 1 else S.TASKS_JS
        if path == "frontend/index.html":
            calls["html"] += 1
            return broken_html if calls["html"] == 1 else S.INDEX_HTML
        return files[path]

    provider = S.install_all(RoutedProvider(), frontend=files)
    provider.routes.insert(0, (lambda s, p: p.startswith("Write the file frontend/"), [responder]))
    out = await run_until(project, provider, ProjectManagerAgent(), ResearchAgent(), ArchitectureAgent(),
                          UIUXAgent(), FrontendAgent())
    assert calls == {"js": 2, "html": 2}
    assert all(f.valid for f in out["frontend"].files)
    repair_prompts = [p for _, p in provider.calls if "had these problems" in p]
    assert any("forbidden frontend framework: React" in p for p in repair_prompts)
    assert any("js/pages/missing.js" in p for p in repair_prompts)


async def test_frontend_flags_unknown_api_calls_when_repair_fails(project):
    bad_js = S.TASKS_JS.replace('"/api/tasks", {', '"/api/todos", {')
    files = {**S.FRONTEND_FILES, "frontend/js/pages/tasks.js": bad_js}
    provider = S.install_all(RoutedProvider(), frontend=files)
    out = await run_until(project, provider, ProjectManagerAgent(), ResearchAgent(), ArchitectureAgent(),
                          UIUXAgent(), FrontendAgent())
    bad = next(f for f in out["frontend"].files if f.path.endswith("tasks.js"))
    assert not bad.valid and "Calls /api/todos which is not in the API contract" in bad.issues[0]
    assert "still have issues" in FrontendAgent().summarize(out["frontend"])


async def test_backend_adds_missing_endpoint_in_targeted_pass(project):
    rounds = {"n": 0}

    def router(_s, prompt):
        rounds["n"] += 1
        return S.ROUTER_FULL if rounds["n"] == 1 else S.ROUTER_FULL + S.ROUTER_DELETE

    backend = {**S.BACKEND_FILES}
    provider = S.install_all(RoutedProvider(), backend=backend)
    provider.routes.insert(0, (lambda s, p: p.startswith("Write the file backend/app/routers/tasks.py"), [router]))
    out = await run_until(project, provider, *core_agents())
    assert rounds["n"] == 2
    assert out["backend"].endpoint_coverage == {k: True for k in out["backend"].endpoint_coverage}
    assert any("DELETE /api/tasks/{task_id}" in p for _, p in provider.calls if "previous version was missing" in p)
    with session_scope() as db:  # router was written twice -> two versions + a backup on disk
        versions = db.scalars(select(GeneratedFile.version).where(
            GeneratedFile.project_id == project, GeneratedFile.path == "backend/app/routers/tasks.py")).all()
        assert sorted(versions) == [1, 2]


async def test_backend_rejects_unknown_packages_and_bad_local_imports(project):
    bad_router = "import stripe\nfrom app.models import Ticket\n" + S.ROUTER_FULL + S.ROUTER_DELETE
    provider = S.install_all(RoutedProvider(), backend={**S.BACKEND_FILES, "backend/app/routers/tasks.py": bad_router})
    out = await run_until(project, provider, *core_agents())
    f = next(a for a in out["backend"].files if a.path == "backend/app/routers/tasks.py")
    assert not f.valid
    assert any("not allowed" in i and "stripe" in i for i in f.issues)
    assert any("import Ticket: not defined in backend/app/models.py" in i for i in f.issues)


async def test_rerunning_project_manager_replaces_pending_tasks(project):
    provider = S.install_all(RoutedProvider())
    await ProjectManagerAgent().run(ctx_for(project, provider))
    await ProjectManagerAgent().run(ctx_for(project, provider))
    with session_scope() as db:
        assert len(db.scalars(select(Task).where(Task.project_id == project)).all()) == 8


async def test_outputs_survive_in_persistent_memory(project):
    provider = S.install_all(RoutedProvider())
    await ProjectManagerAgent().run(ctx_for(project, provider))
    fresh = AgentContext.for_project(project, llm=make_llm(RoutedProvider()), events=EventManager())
    saved = fresh.get_output("project_manager")
    assert saved["summary"] == S.REQUIREMENTS["summary"]
    assert json.dumps(saved)  # JSON-serialisable
