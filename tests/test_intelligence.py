"""Phase 6: embedding RAG, Memory, Supervisor and Dependency agents."""
from __future__ import annotations

import shutil

import pytest
from sqlalchemy import select

import app.agents.security_agent as security_mod
from app.agents.base_agent import AgentContext
from app.agents.dependency_agent import DependencyAgent
from app.agents.memory_agent import MemoryAgent
from app.agents.research_agent import ResearchAgent
from app.agents.supervisor_agent import SupervisorAgent
from app.config.settings import BASE_DIR
from app.database.database import session_scope
from app.database.models import Task
from app.orchestration.event_manager import EventManager
from app.orchestration.hooks import install_default_hooks
from app.orchestration.orchestrator import Orchestrator
from app.orchestration.workflow_manager import DEFAULT_WORKFLOW, workflow_tasks
from app.rag.embedding_service import HashingEmbedder
from app.rag.rag_engine import RAGEngine
from app.services import execution_service as ex
from app.services.file_manager import file_locks
from app.services.project_service import ProjectService
from app.services.self_healing import testing_with_self_healing as self_healing_handler
from app.utils.exceptions import ConflictError
from tests import sample_outputs as S
from tests.fakes import RoutedProvider, make_llm
from tests.test_orchestrator import CORE
from tests.test_quality import provider_with


@pytest.fixture()
def kb(tmp_path):
    shutil.copytree(BASE_DIR / "knowledge_base" / "core", tmp_path / "core")
    return tmp_path


@pytest.fixture()
def project(client):
    with session_scope() as db:
        return ProjectService(db).create(name="Smart", description="Build a simple task management application.",
                                         llm_provider="groq").id


# ------------------------------------------------------------------ RAG
def test_embeddings_capture_subword_similarity():
    e = HashingEmbedder()
    a, b, c = e.embed(["user authentication with tokens", "authenticate users", "css grid layout"])
    assert float(a @ b) > float(a @ c) and abs(float(a @ a) - 1) < 1e-5


def test_hybrid_search_relevance_sources_and_filtering(kb):
    engine = RAGEngine(kb)
    stats = engine.index()
    assert stats["documents"] == 7 and stats["added"] == 7
    hits = engine.search("how should I store user passwords securely", top_k=3)
    assert hits[0].metadata["path"] == "core/auth_security.md" and hits[0].metadata["section"] == "Password storage"
    assert hits[0].metadata["source"].startswith("https://owasp.org") and "similarity" in hits[0].metadata
    assert engine.search("speed up list queries that load related rows")[0].metadata["section"] == "Avoiding N+1 queries"
    assert engine.search("quantum chromodynamics lattice gauge") == []  # irrelevant docs are not injected
    context, sources = engine.build_context("deploy with docker containers", top_k=2)
    assert context.startswith("[S1]") and sources[0]["source"].endswith("deployment/docker/")


def test_incremental_indexing_and_persistence(kb):
    engine = RAGEngine(kb)
    engine.index()
    assert engine.index()["added"] == 0  # nothing re-embedded
    stats = engine.add_document("graphql.md", "# GraphQL\n\nGraphQL lets clients request exactly the fields they need "
                                "from a single endpoint using a typed schema.", title="GraphQL basics",
                                source="https://graphql.org")
    assert stats["added"] == 1
    reloaded = RAGEngine(kb)  # loads the persisted vectors
    assert len(reloaded.store) == stats["chunks"]
    assert reloaded.search("graphql typed schema fields")[0].metadata["title"] == "GraphQL basics"
    (kb / "core" / "testing.md").unlink()
    assert reloaded.index()["removed"] == 1
    with pytest.raises(Exception):
        engine.add_document("../evil.md", "content that is long enough")


def test_knowledge_api(client):
    r = client.post("/api/knowledge", json={"filename": "stripe_notes.md", "title": "Stripe payments",
                                             "content": "# Payments\n\nStripe Checkout hosts the payment page; the "
                                                        "server creates a Checkout Session with the secret key."})
    assert r.status_code == 201
    hits = client.get("/api/knowledge/search", params={"q": "create a checkout session for payments"}).json()
    assert hits and hits[0]["title"] == "Stripe payments"
    assert any(d["title"] == "Stripe payments" for d in client.get("/api/knowledge").json()["documents"])
    assert client.post("/api/knowledge", json={"filename": "../x.md", "content": "a" * 30}).status_code == 422
    (BASE_DIR / "knowledge_base" / "uploads" / "stripe_notes.md").unlink()
    client.post("/api/knowledge/reindex")


@pytest.mark.asyncio
async def test_research_agent_uses_hybrid_rag(project, kb):
    provider = S.install_all(RoutedProvider())
    from app.agents.project_manager_agent import ProjectManagerAgent
    await ProjectManagerAgent().run(AgentContext.for_project(project, llm=make_llm(provider), events=EventManager()))
    report = await ResearchAgent(retriever=RAGEngine(kb)).run(
        AgentContext.for_project(project, llm=make_llm(provider), events=EventManager()))
    assert report.sources and all(s.source for s in report.sources)
    prompt = next(p for _, p in provider.calls if "Produce recommendations covering" in p)
    assert "(source: https://" in prompt


# ------------------------------------------------------------------ full workflow with Memory + Supervisor hooks
@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    monkeypatch.setattr(security_mod, "pypi_vulnerabilities", lambda n, v: [])


def full_orchestrator(provider, workflow=None):
    wf = workflow or tuple(n for n in DEFAULT_WORKFLOW if n.agent_id not in ("documentation", "deployment"))
    orch = Orchestrator(events=EventManager(), llm=make_llm(provider), workflow=wf)
    install_default_hooks(orch)
    orch.node_handlers["testing"] = self_healing_handler
    return orch


@pytest.mark.asyncio
async def test_full_workflow_with_memory_supervisor_and_dependencies(project):
    ex.set_host_approval(project, True)
    provider = provider_with()
    orch = full_orchestrator(provider)
    assert [type(h).__name__ for h in orch.hooks] == ["SupervisorAgent", "MemoryAgent", "CheckpointHook"]
    await orch.start(project)
    await orch.wait(project, timeout=300)
    with session_scope() as db:
        st = {t.agent_id: (t.status.value, t.error) for t in workflow_tasks(db, project)}
    bad = {k: v for k, v in st.items() if v[0] != "completed"}
    assert not bad, bad

    ctx = AgentContext.for_project(project, llm=make_llm(provider))
    dep = ctx.get_output("dependency")
    assert dep["ok"], dep
    assert any(r.startswith("fastapi==") for r in dep["requirements"])
    assert ctx.files.read("requirements.txt").splitlines()[1].count("==") == 1
    assert "pytest" in ctx.files.read("requirements-dev.txt")

    # Memory: persistent decisions, files, tasks — visible from a fresh context (as after a restart)
    snapshot = await MemoryAgent().run(AgentContext.for_project(project, llm=make_llm(provider), events=EventManager()))
    agents_with_decisions = {d["agent"] for d in snapshot.decisions}
    assert {"project_manager", "architecture", "database", "testing", "security"} <= agents_with_decisions
    assert snapshot.files > 10 and "testing" in snapshot.completed_tasks and snapshot.pending_tasks == []
    brief = MemoryAgent.recall(project)
    assert "Build a simple task management application" in brief and "research decided" in brief

    sup = await SupervisorAgent().run(AgentContext.for_project(project, llm=make_llm(provider), events=EventManager()))
    assert sup.consistent, sup.checks


@pytest.mark.asyncio
async def test_supervisor_stops_useless_retries_and_records_errors(project):
    from app.services.llm_service import LLMService
    from app.config.llm_config import ProviderConfig
    no_key = LLMService(provider_configs=lambda: {n: ProviderConfig(n, None, "m") for n in ("groq", "openai", "anthropic", "gemini")},
                        default_provider="groq")
    orch = Orchestrator(events=EventManager(), llm=no_key, workflow=CORE)
    install_default_hooks(orch)
    await orch.start(project)
    await orch.wait(project, timeout=30)
    with session_scope() as db:
        pm = next(t for t in workflow_tasks(db, project) if t.agent_id == "project_manager")
        assert pm.status.value == "failed" and pm.attempts == 1  # not retried: a missing key cannot be fixed by retrying
    ctx = AgentContext.for_project(project, llm=no_key)
    from app.database.repositories import MemoryRepository
    with session_scope() as db:
        mem = MemoryRepository(db)
        assert mem.get_namespace(project, "errors")["log"][0]["type"] == "LLMNotConfiguredError"
        sup = mem.get_namespace(project, "supervisor")
        assert sup["decisions"][0]["decision"].startswith("not retried") and sup["escalations"]
    assert ctx.get_output("project_manager") is None


def test_file_locks_prevent_conflicting_writes(project):
    ctx = AgentContext.for_project(project, llm=make_llm(RoutedProvider()))
    assert file_locks.acquire(project, "frontend", ["frontend/"]) == []
    assert file_locks.acquire(project, "integration", ["frontend/js/"])  # overlapping scope refused
    with pytest.raises(ConflictError):
        ctx.files.write("frontend/index.html", "<html></html>", agent_id="backend")
    ctx.files.write("frontend/index.html", "<html></html>", agent_id="frontend")  # the owner may write
    file_locks.release(project, "frontend")
    ctx.files.write("frontend/index.html", "<html>2</html>", agent_id="backend", overwrite=True)


@pytest.mark.asyncio
async def test_dependency_agent_flags_missing_and_unknown_packages(project):
    provider = S.install_all(RoutedProvider())
    orch = Orchestrator(events=EventManager(), llm=make_llm(provider), workflow=CORE)
    await orch.start(project)
    await orch.wait(project, timeout=60)
    ctx = AgentContext.for_project(project, llm=make_llm(provider), events=EventManager())
    ctx.files.write("backend/app/extra.py", "import yaml\nimport nonexistent_pdfkit\n")
    provider.on("Map these Python import names", {"mappings": {"nonexistent_pdfkit": "nonexistent-pdfkit"}})
    report = await DependencyAgent().run(ctx)
    assert report.imports["nonexistent_pdfkit"] == "nonexistent-pdfkit"
    assert "nonexistent-pdfkit" in report.missing_from_requirements and "nonexistent-pdfkit" in report.not_installed
    assert not report.ok


def test_memory_and_sandbox_endpoints(client):
    p = client.post("/api/projects", json={"name": "Mem API", "description": "Build a simple task management application."}).json()
    mem = client.get(f"/api/projects/{p['id']}/memory").json()
    assert mem["requirements"]["original_request"]["name"] == "Mem API"
    sb = client.get(f"/api/projects/{p['id']}/sandbox").json()
    assert sb["mode"] in ("docker", "host") and sb["host_approved"] is False
    assert client.post(f"/api/projects/{p['id']}/sandbox/approve-host?approve=true").json() == {"host_approved": True}
