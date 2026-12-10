"""Phase 8: documentation, deployment and full end-to-end runs through the HTTP API."""
from __future__ import annotations

import time

import pytest
import tomllib
import yaml

import app.agents.security_agent as security_mod
from app.agents.base_agent import AgentContext
from app.agents.deployment_agent import check_dockerfile
from app.config.settings import BASE_DIR
from app.orchestration import orchestrator as orch_mod
from app.orchestration.event_manager import event_manager
from app.orchestration.hooks import install_default_hooks
from app.orchestration.orchestrator import Orchestrator
from app.services import execution_service as ex
from app.services.self_healing import testing_with_self_healing as self_healing_handler
from tests.fakes import make_llm
from tests.test_changes import install_change
from tests.test_quality import BREAKS_DELETE, BUGGY_ROUTER, FIXED_ROUTER, provider_with

README = {"overview": "A small web app to manage personal tasks.",
          "features": ["Create tasks", "Mark tasks as done via PATCH /api/tasks/{task_id}", "Delete tasks"],
          "usage": ["Open the app", "Type a task title and press Add", "Click a task to complete it"], "notes": []}


def e2e_provider(**kw):
    p = provider_with(**kw)
    bad = {**README, "features": README["features"] + ["Export tasks with GET /api/export"]}
    p.on(lambda s, q: "Write the README overview" in q and "previous answer" not in q, bad)
    p.on("Write the README overview", README)
    return p


@pytest.fixture()
def api_orchestrator(monkeypatch):
    """Use the real global orchestrator wiring (all hooks + self-healing) with a scripted model."""
    monkeypatch.setattr(security_mod, "pypi_vulnerabilities", lambda n, v: [])
    holder = {}

    def install(provider):
        orch = Orchestrator(events=event_manager, llm=make_llm(provider))
        install_default_hooks(orch)
        orch.node_handlers["testing"] = self_healing_handler
        orch_mod.set_orchestrator(orch)
        holder["orch"] = orch
        return orch

    yield install
    orch_mod.set_orchestrator(None)


def wait_for(client, pid, timeout=300):
    deadline = time.time() + timeout
    while time.time() < deadline:
        wf = client.get(f"/api/projects/{pid}/workflow").json()
        if wf["nodes"] and not wf["active"]:
            return wf
        time.sleep(0.2)
    raise AssertionError("workflow did not finish")


def test_case_1_and_3_full_platform_run_through_the_api(client, api_orchestrator):
    """Idea in → all 15 agents (with a planted bug the self-healing loop must fix) → docs → deployable."""
    api_orchestrator(e2e_provider(router=BUGGY_ROUTER, fixes=(BREAKS_DELETE, FIXED_ROUTER)))
    p = client.post("/api/projects", json={"name": "Task Manager",
                                           "description": "Build a simple task management application."}).json()
    client.post(f"/api/projects/{p['id']}/sandbox/approve-host?approve=true")
    assert client.post(f"/api/projects/{p['id']}/start", json={}).status_code == 202
    wf = wait_for(client, p["id"])
    states = {n["agent_id"]: (n["status"], n["error"]) for n in wf["nodes"]}
    assert len(states) == 15 and all(s == "completed" for s, _ in states.values()), states
    assert wf["status"] == "completed" and wf["progress"] == 100

    files = {f["path"] for f in client.get(f"/api/projects/{p['id']}/files").json() if f["type"] == "file"}
    assert {"README.md", "documentation/API.md", "documentation/ARCHITECTURE.md", "documentation/SETUP.md",
            "documentation/DEVFORGE_REPORT.md", "Dockerfile", "docker-compose.yml", ".env.example",
            "deployment/fly.toml", "deployment/render.yaml", "requirements.txt", "tests/test_api.py"} <= files

    def read(path):
        return client.get(f"/api/projects/{p['id']}/files/content", params={"path": path}).json()["content"]

    api_doc = read("documentation/API.md")
    assert "OpenAPI schema" in api_doc and "`PATCH /api/tasks/{task_id}`" in api_doc and "### TaskCreate" in api_doc
    readme = read("README.md")
    assert "/api/export" not in readme and "8/8 tests passed" in readme  # invented endpoint repaired away; real test status
    assert "```mermaid" in read("documentation/ARCHITECTURE.md")
    assert check_dockerfile(read("Dockerfile")) == [] and yaml.safe_load(read("docker-compose.yml"))["services"]["app"]
    tomllib.loads(read("deployment/fly.toml"))
    report = read("documentation/DEVFORGE_REPORT.md")
    assert "| Deployment | completed |" in report and "Latest test run: passed 8" in report

    tests = client.get(f"/api/projects/{p['id']}/tests").json()["report"]
    assert tests["bugs_identified"] == 1 and tests["bugs_resolved"] == 1  # test case 3 inside the full run
    dep = client.get(f"/api/projects/{p['id']}/deployment").json()
    assert dep["report"]["ready"] is True
    assert [v["label"] for v in client.get(f"/api/projects/{p['id']}/versions").json()][-1] == "Final application"

    # ---- deployment needs two explicit steps; tools that are missing are reported, not faked
    plan = client.post(f"/api/projects/{p['id']}/deploy", json={"provider": "docker-local"}).json()
    assert plan["status"] == "awaiting_approval" and plan["plan"][0].startswith("docker build")
    assert client.post(f"/api/projects/{p['id']}/deployments/{plan['id']}/approve").status_code == 422
    assert client.post(f"/api/projects/{p['id']}/deployments/{plan['id']}/approve?confirm=true").status_code == 202
    for _ in range(50):
        last = client.get(f"/api/projects/{p['id']}/deployment").json()["history"][0]
        if last["status"] not in ("awaiting_approval", "deploying"):
            break
        time.sleep(0.1)
    from app.security import sandbox
    if not sandbox.docker_available():
        assert last["status"] == "failed" and "Docker daemon running" in last["logs"]
    render = client.post(f"/api/projects/{p['id']}/deploy", json={"provider": "render"}).json()
    assert "status" in render, render
    client.post(f"/api/projects/{p['id']}/deployments/{render['id']}/reject")
    assert client.get(f"/api/projects/{p['id']}/deployment").json()["history"][0]["status"] == "rejected"

    # ---- test case 2: add a feature to the existing project through the API; quality agents re-run
    provider = orch_mod.get_orchestrator().llm._provider_factory("groq", "k", 1)
    install_change(provider)
    rec = client.post(f"/api/projects/{p['id']}/modify", json={"request": "Add user authentication to my existing project."}).json()
    assert rec["status"] == "applying"
    for _ in range(300):
        changes = client.get(f"/api/projects/{p['id']}/changes").json()
        wf = client.get(f"/api/projects/{p['id']}/workflow").json()
        if changes[0]["status"] not in ("applying", "planned") and not wf["active"]:
            break
        time.sleep(0.2)
    assert changes[0]["status"] == "applied", changes[0]
    states = {n["agent_id"]: n["status"] for n in wf["nodes"]}
    assert states["testing"] == "completed" and states["security"] == "completed", states  # existing tests still pass
    assert "class User(Base)" in read("backend/app/models.py")


def test_deploy_refused_when_not_ready(client):
    p = client.post("/api/projects", json={"name": "Unready", "description": "Build a simple task management application."}).json()
    r = client.post(f"/api/projects/{p['id']}/deploy", json={"provider": "docker-local"})
    assert r.status_code == 409 and "has not prepared" in r.json()["message"]
    assert client.post(f"/api/projects/{p['id']}/deploy", json={"provider": "heroku"}).status_code == 422


def test_platform_docker_files_are_valid():
    compose = yaml.safe_load((BASE_DIR / "docker-compose.yml").read_text())
    assert {"devforge", "postgres"} <= set(compose["services"])
    for name in ("Dockerfile", "deployment/runner.Dockerfile"):
        text = (BASE_DIR / name).read_text()
        assert text.startswith("#") and "FROM python:3.12-slim" in text and check_dockerfile(text) == []
