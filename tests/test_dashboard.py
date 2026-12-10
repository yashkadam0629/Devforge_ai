"""Phase 7: dashboard pages and the monitoring endpoints they use."""
from __future__ import annotations

import re
import time

import pytest

import app.agents.security_agent as security_mod
from app.config.settings import BASE_DIR
from app.database.database import session_scope
from app.orchestration.workflow_manager import DEFAULT_WORKFLOW, workflow_tasks
from app.services import execution_service as ex
from app.services.project_service import ProjectService
from app.utils.validators import validate_html, validate_js
from tests.test_intelligence import full_orchestrator
from tests.test_quality import BREAKS_DELETE, BUGGY_ROUTER, FIXED_ROUTER, provider_with

PAGES = ["dashboard", "new_project", "workspace", "agents", "code", "testing", "deployment", "settings"]


@pytest.mark.parametrize("page", PAGES)
def test_pages_are_valid_and_assets_exist(client, page):
    r = client.get(f"/ui/{page}.html")
    assert r.status_code == 200
    assert validate_html(r.text) == []
    for ref in re.findall(r'(?:href|src)="((?:css|js)/[^"]+)"', r.text):
        assert client.get(f"/ui/{ref}").status_code == 200, ref
    assert not re.search(r"react|vue|angular", r.text, re.I)


def test_all_dashboard_javascript_parses():
    for js in (BASE_DIR / "frontend" / "js").glob("*.js"):
        assert validate_js(js.read_text()) == [], js.name


@pytest.fixture()
def built(client, monkeypatch):
    monkeypatch.setattr(security_mod, "pypi_vulnerabilities", lambda n, v: [])
    with session_scope() as db:
        pid = ProjectService(db).create(name="Dash", description="Build a simple task management application.",
                                        llm_provider="groq").id
    ex.set_host_approval(pid, True)
    return pid


@pytest.mark.asyncio
async def test_monitoring_endpoints_reflect_a_real_run(client, built):
    orch = full_orchestrator(provider_with(router=BUGGY_ROUTER, fixes=(BREAKS_DELETE, FIXED_ROUTER)))
    await orch.start(built)
    await orch.wait(built, timeout=300)
    tests = client.get(f"/api/projects/{built}/tests").json()
    assert tests["report"]["bugs_identified"] == 1 and tests["report"]["bugs_resolved"] == 1
    assert len(tests["results"]) == tests["report"]["total"] and len(tests["history"]) == 2
    assert tests["history"][1]["failed"] == 1 and tests["history"][0]["failed"] == 0
    assert tests["security"]["passed"] is True
    debug = client.get(f"/api/projects/{built}/debug-history").json()
    assert [d["outcome"] for d in debug] == ["fixed", "failed"]
    usage = client.get(f"/api/projects/{built}/usage/agents").json()
    assert {u["agent_id"] for u in usage} >= {"project_manager", "backend", "debugging"}
    assert all(u["estimated_cost_usd"] is None for u in usage)  # no pricing configured -> no invented cost
    runs = client.get(f"/api/projects/{built}/agents/testing/executions").json()
    assert len(runs) == 2 and all(r["status"] == "completed" for r in runs)
    logs = client.get(f"/api/projects/{built}/logs", params={"agent_id": "debugging"}).json()
    assert logs and all(l["agent_id"] == "debugging" for l in logs)


@pytest.mark.asyncio
async def test_disabled_optional_agents_are_skipped_not_faked(client, built):
    assert client.put("/api/settings", json={"disabled_agents": ["security"]}).status_code == 422
    view = client.put("/api/settings", json={"disabled_agents": ["performance", "code_review"]}).json()
    agents = {a["id"]: a for a in view["agents"]}
    assert agents["performance"]["optional"] and not agents["performance"]["enabled"]
    try:
        orch = full_orchestrator(provider_with())
        await orch.start(built)
        await orch.wait(built, timeout=300)
        with session_scope() as db:
            st = {t.agent_id: (t.status.value, t.error) for t in workflow_tasks(db, built)}
        assert st["performance"] == ("blocked", "Disabled in Settings (optional agent)")
        assert st["code_review"][0] == "blocked" and st["security"][0] == "completed"
    finally:
        client.put("/api/settings", json={"disabled_agents": []})
