"""Phase 5: sandbox, integration, review, testing, self-healing debugging, security, performance.
Generated code really runs here — in the sandbox (host mode with network namespace + rlimits)."""
from __future__ import annotations

import pytest
from sqlalchemy import select

import app.agents.security_agent as security_mod
from app.agents.base_agent import AgentContext
from app.agents.code_review_agent import CodeReviewAgent
from app.agents.integration_agent import IntegrationAgent
from app.agents.security_agent import SecurityAgent, SecurityCheckFailed, scan_dependencies
from app.agents.testing_agent import TestingAgent, check_test_file
from app.database.database import session_scope
from app.database.models import DebugHistory, ProjectStatus, TestResult
from app.orchestration.event_manager import EventManager
from app.orchestration.orchestrator import Orchestrator
from app.orchestration.workflow_manager import DEFAULT_WORKFLOW, WorkflowNode, workflow_tasks
from app.security import sandbox
from app.services import execution_service as ex
from app.services.project_service import ProjectService
from app.services.self_healing import testing_with_self_healing as self_healing_handler
from tests import sample_outputs as S
from tests.fakes import RoutedProvider, make_llm
from tests.test_orchestrator import CORE

pytestmark = pytest.mark.skipif(sandbox.resolve_mode() == "disabled", reason="sandbox disabled")

TEST_API = '''def _create(client, title="Write tests"):
    r = client.post("/api/tasks", json={"title": title})
    assert r.status_code == 201
    return r.json()


def test_create_task(client):
    task = _create(client)
    assert task["title"] == "Write tests" and task["done"] is False


def test_list_tasks(client):
    _create(client, "a")
    _create(client, "b")
    assert [t["title"] for t in client.get("/api/tasks").json()] == ["b", "a"] or len(client.get("/api/tasks").json()) == 2


def test_complete_task(client):
    task = _create(client)
    r = client.patch(f"/api/tasks/{task['id']}", json={"done": True})
    assert r.status_code == 200
    assert r.json()["done"] is True


def test_delete_task(client):
    task = _create(client)
    assert client.delete(f"/api/tasks/{task['id']}").status_code == 204
    assert client.get("/api/tasks").json() == []


def test_validation_error(client):
    assert client.post("/api/tasks", json={"title": ""}).status_code == 422


def test_update_missing_task_404(client):
    assert client.patch("/api/tasks/999", json={"done": True}).status_code == 404
'''
BUGGY_ROUTER = (S.ROUTER_FULL + S.ROUTER_DELETE).replace("    task.done = body.done\n", "")
FIXED_ROUTER = S.ROUTER_FULL + S.ROUTER_DELETE
BREAKS_DELETE = S.ROUTER_FULL  # fixes PATCH but loses DELETE -> must be rejected by the regression run

QUALITY = CORE + (
    WorkflowNode("integration", ("frontend", "backend"), priority=40),
    WorkflowNode("testing", ("integration",), priority=45, max_attempts=1),
    WorkflowNode("code_review", ("integration",), optional=True, priority=50),
    WorkflowNode("security", ("integration",), priority=50),
    WorkflowNode("performance", ("integration",), optional=True, priority=55),
)
DIAGNOSIS = {"root_cause": "update_task never assigns body.done to the task", "category": "functional",
             "target_file": "backend/app/routers/tasks.py", "fix_instructions": "Set task.done = body.done before commit",
             "test_is_wrong": False, "confidence": "high"}


@pytest.fixture(autouse=True)
def no_network_vuln_lookup(monkeypatch):
    monkeypatch.setattr(security_mod, "pypi_vulnerabilities", lambda name, version: [])


@pytest.fixture()
def project(client):
    with session_scope() as db:
        return ProjectService(db).create(name="Quality", description="Build a simple task management application.",
                                         llm_provider="groq").id


def provider_with(router=FIXED_ROUTER, fixes=(FIXED_ROUTER,), diagnosis=DIAGNOSIS):
    p = S.install_all(RoutedProvider(), backend={**S.BACKEND_FILES, "backend/app/routers/tasks.py": router})
    p.on(lambda s, q: q.startswith("Write tests/test_api.py"), TEST_API)
    p.on("Review this generated application", {"findings": [
        {"file": "backend/app/routers/tasks.py", "line": 30, "severity": "low", "category": "logic",
         "message": "update_task does not check for an empty body"}], "summary": "Solid CRUD code."})
    p.on("Endpoints requiring auth:", {"findings": [], "summary": "No authentication in v1."})
    p.on("Measured timings", {"findings": [], "summary": "Add pagination to GET /api/tasks when data grows."})
    p.on(lambda s, q: q.startswith("A test is failing."), diagnosis)
    p.on(lambda s, q: q.startswith("Fix backend/app/routers/tasks.py."), *fixes)
    return p


def orchestrator_for(provider, workflow=QUALITY):
    orch = Orchestrator(events=EventManager(), llm=make_llm(provider), workflow=workflow)
    orch.node_handlers["testing"] = self_healing_handler
    return orch


def node(pid, agent_id):
    with session_scope() as db:
        return next(t for t in workflow_tasks(db, pid) if t.agent_id == agent_id)


def output(pid, agent_id):
    return AgentContext.for_project(pid, llm=make_llm(RoutedProvider())).get_output(agent_id)


# ------------------------------------------------------------------ sandbox
def test_sandbox_isolation(tmp_path):
    r = sandbox.run(["{python}", "-c", "import os, socket\nprint(sorted(os.environ))\n"
                     "socket.create_connection(('pypi.org', 443), timeout=3)"], tmp_path, timeout=20, mode="host")
    assert "ANTHROPIC_API_KEY" not in r.stdout and "GROQ_API_KEY" not in r.stdout
    if r.network_isolated:
        assert r.exit_code != 0 and ("gaierror" in r.stderr or "unreachable" in r.stderr.lower())
    t = sandbox.run(["{python}", "-c", "while True: pass"], tmp_path, timeout=2, mode="host")
    assert t.timed_out and not t.ok


def test_prepare_copy_excludes_internal_and_applies_overrides(tmp_path):
    (tmp_path / ".devforge").mkdir()
    (tmp_path / ".devforge" / "secret").write_text("x")
    (tmp_path / "a.py").write_text("old")
    copy = sandbox.prepare_copy(tmp_path, {"a.py": "new", "b/c.py": "c"})
    assert not (copy / ".devforge").exists() and (copy / "a.py").read_text() == "new" and (copy / "b/c.py").exists()
    with pytest.raises(Exception):
        sandbox.prepare_copy(tmp_path, {"../escape.py": "x"})


def test_execution_requires_approval_in_host_mode(project):
    if sandbox.resolve_mode() != "host":
        pytest.skip("Docker sandbox in use")
    with pytest.raises(sandbox.SandboxApprovalRequired):
        ex.ensure_can_execute(project)
    ex.set_host_approval(project, False)
    with pytest.raises(sandbox.SandboxUnavailable):
        ex.ensure_can_execute(project)
    ex.set_host_approval(project, True)
    assert ex.ensure_can_execute(project) == "host"


def test_junit_parsing_and_classification():
    xml = """<testsuites><testsuite><testcase classname="tests.test_api" name="test_ok" time="0.01"/>
    <testcase classname="tests.test_api" name="test_bad" time="0.02"><failure message="assert 404 == 200">trace</failure></testcase>
    <testcase classname="tests.test_api.TestAuth" name="test_login" time="0"><error message="401 Unauthorized"/></testcase>
    <testcase classname="tests.test_x" name="test_skip"><skipped message="no"/></testcase></testsuite></testsuites>"""
    cases = {c.nodeid: c for c in ex.parse_junit(xml)}
    assert cases["tests/test_api.py::test_ok"].outcome == "passed"
    assert cases["tests/test_api.py::test_bad"].category.value == "integration"
    assert cases["tests/test_api.py::TestAuth::test_login"].category.value == "security"
    assert cases["tests/test_x.py::test_skip"].outcome == "skipped"


def test_generated_test_file_checks():
    assert check_test_file(TEST_API) == []
    bad = "import requests\n\ndef test_a():\n    requests.get('https://example.com')\n"
    issues = " ".join(check_test_file(bad))
    assert "at least" in issues and "client" in issues and "requests" in issues and "external URLs" in issues


def test_dependency_scan_reports_unavailable_instead_of_clean():
    def broken(name, version):
        raise ConnectionError("no network")
    scan = scan_dependencies("fastapi\nsqlalchemy==2.0.0\n", broken)
    assert scan.status == "unavailable" and scan.vulnerable == [] and "lookup failed" in scan.note
    vulnerable = scan_dependencies("jinja2==2.10\n", lambda n, v: [{"id": "PYSEC-X", "aliases": [], "fixed_in": ["2.11.3"],
                                                                     "summary": "ReDoS"}])
    assert vulnerable.status == "completed" and vulnerable.vulnerable[0]["package"] == "jinja2"


# ------------------------------------------------------------------ full quality workflow
@pytest.mark.asyncio
async def test_quality_workflow_passes_on_correct_code(project):
    ex.set_host_approval(project, True)
    orch = orchestrator_for(provider_with())
    await orch.start(project)
    await orch.wait(project, timeout=180)
    st = {a: node(project, a).status.value for a in ("integration", "testing", "code_review", "security", "performance")}
    assert st == dict.fromkeys(st, "completed"), {a: node(project, a).error for a in st}
    integ = output(project, "integration")
    assert integ["ok"] and "PATCH /api/tasks/{}" in integ["frontend_calls"]
    assert integ["runtime"][0]["path"] == "/" and integ["runtime"][0]["status"] == 200
    tests = output(project, "testing")
    assert tests["failed"] == 0 and tests["passed"] == tests["total"] >= 8  # 6 api + 2 smoke
    assert tests["coverage_percent"] is None or tests["coverage_percent"] > 50
    review = output(project, "code_review")
    assert any(f["source"] == "llm" for f in review["findings"]) and 0 <= review["score"] <= 100
    assert output(project, "security")["passed"] is True
    perf = output(project, "performance")
    assert any(f["category"] == "pagination" for f in perf["findings"]) and perf["endpoint_timings"]
    with session_scope() as db:
        assert db.scalars(select(TestResult).where(TestResult.project_id == project)).first() is not None


@pytest.mark.asyncio
async def test_controlled_failure_is_debugged_and_fixed(project):
    """Spec test case 3: testing finds the failure, debugging diagnoses it, the backend agent's
    correction is verified in isolation, tests re-run, and the final status is accurate."""
    ex.set_host_approval(project, True)
    provider = provider_with(router=BUGGY_ROUTER, fixes=(BREAKS_DELETE, FIXED_ROUTER))
    orch = orchestrator_for(provider)
    await orch.start(project)
    await orch.wait(project, timeout=240)
    assert node(project, "testing").status.value == "completed", node(project, "testing").error
    report = output(project, "testing")
    assert report["failed"] == 0 and report["bugs_identified"] == 1 and report["bugs_resolved"] == 1
    ctx = AgentContext.for_project(project, llm=make_llm(provider))
    assert "task.done = body.done" in ctx.files.read("backend/app/routers/tasks.py")
    with session_scope() as db:
        history = db.scalars(select(DebugHistory).where(DebugHistory.project_id == project)
                             .order_by(DebugHistory.created_at)).all()
        assert [h.outcome for h in history] == ["failed", "fixed"]  # the delete-breaking fix was rejected
    debug = output(project, "debugging")
    assert debug["fixed"] == ["tests/test_api.py::test_complete_task"]
    rejected = [p for _, p in provider.calls if p.startswith("A test is failing.")]
    assert len(rejected) == 2 and "did not work" in rejected[1]  # second diagnosis knows the first fix failed
    assert ctx.files.history("backend/app/routers/tasks.py")[-1].created_by_agent == "backend"


@pytest.mark.asyncio
async def test_unfixable_failure_is_reported_and_blocks(project, monkeypatch):
    from app.config import settings as settings_mod
    monkeypatch.setattr(settings_mod.get_settings(), "max_debug_retries", 2)
    ex.set_host_approval(project, True)
    provider = provider_with(router=BUGGY_ROUTER, fixes=(BUGGY_ROUTER.replace("# noqa", "") + "\n# attempt\n",
                                                         BUGGY_ROUTER + "\n# attempt 2\n"))
    wf = QUALITY + (WorkflowNode("deployment", ("testing",)),)
    orch = orchestrator_for(provider, wf)
    await orch.start(project)
    await orch.wait(project, timeout=240)
    t = node(project, "testing")
    assert t.status.value == "failed" and "still failing" in t.error
    assert node(project, "deployment").status.value == "blocked"
    assert node(project, "security").status.value == "completed"  # independent work continued
    report = output(project, "testing")
    assert report["unresolved"] == ["tests/test_api.py::test_complete_task"] and report["bugs_resolved"] == 0
    with session_scope() as db:
        assert len(db.scalars(select(DebugHistory).where(DebugHistory.project_id == project)).all()) == 2  # retry limit


@pytest.mark.asyncio
async def test_host_execution_needs_approval_in_workflow(project):
    if sandbox.resolve_mode() != "host":
        pytest.skip("Docker sandbox in use")
    orch = orchestrator_for(provider_with())
    await orch.start(project)
    await orch.wait(project, timeout=120)
    integ = node(project, "integration")
    assert integ.status.value == "awaiting_approval" and integ.result["approval"]["type"] == "sandbox_host"
    from app.database.models import Project
    with session_scope() as db:
        assert db.get(Project, project).status == ProjectStatus.AWAITING_APPROVAL
    await orch.approve(project, integ.id, approved=False)
    await orch.wait(project, timeout=120)
    integ_out = output(project, "integration")
    assert integ_out["execution"].startswith("skipped: You declined host execution")
    assert node(project, "testing").status.value == "failed"  # tests cannot be claimed to pass without running


@pytest.mark.asyncio
async def test_security_blocks_hardcoded_secret_and_missing_auth(project):
    ex.set_host_approval(project, True)
    provider = provider_with()
    orch = orchestrator_for(provider, CORE)
    await orch.start(project)
    await orch.wait(project, timeout=60)
    ctx = AgentContext.for_project(project, llm=make_llm(provider), events=EventManager())
    ctx.files.write("backend/app/config.py", S.CONFIG_PY + 'STRIPE_KEY = "' + 'sk_' + 'live_' + '51HxQ2bKz9vLm3NpQrStUvWx' + '"\n', overwrite=True)
    arch = ctx.get_output("architecture")
    arch["api_endpoints"][3]["auth_required"] = True  # DELETE requires auth but the handler has none
    ctx.save_output("architecture", arch)
    with pytest.raises(SecurityCheckFailed):
        await SecurityAgent(vuln_lookup=lambda n, v: []).run(ctx)
    report = output(project, "security")
    cats = {f["category"] for f in report["findings"]}
    assert {"secret", "authorization"} <= cats and report["passed"] is False


@pytest.mark.asyncio
async def test_integration_detects_and_fixes_wrong_frontend_call(project):
    ex.set_host_approval(project, True)
    bad_js = S.TASKS_JS.replace('window.api.patch(`/api/tasks/${id}`', 'window.api.put(`/api/tasks/${id}`')
    provider = provider_with()
    provider.routes.insert(0, (lambda s, p: p.startswith("Write the file frontend/js/pages/tasks.js"), [bad_js]))
    provider.on(lambda s, p: p.startswith("Modify the file frontend/js/pages/tasks.js"), S.TASKS_JS)
    orch = orchestrator_for(provider, CORE)
    await orch.start(project)
    await orch.wait(project, timeout=60)
    ctx = AgentContext.for_project(project, llm=make_llm(provider), events=EventManager())
    assert "window.api.put(" in ctx.files.read("frontend/js/pages/tasks.js")
    report = await IntegrationAgent().run(ctx)
    assert report.fixed_files == ["frontend/js/pages/tasks.js"] and report.ok
    fix_prompt = next(p for _, p in provider.calls if p.startswith("Modify the file frontend/js/pages/tasks.js"))
    assert "PUT /api/tasks/{}" in fix_prompt and "PATCH /api/tasks/{}" in fix_prompt


@pytest.mark.asyncio
async def test_code_review_drops_fabricated_line_numbers(project):
    provider = provider_with()
    orch = orchestrator_for(provider, CORE)
    await orch.start(project)
    await orch.wait(project, timeout=60)
    provider.routes.insert(0, (lambda s, p: p.startswith("Review this generated") and "previous answer" not in p,
                               [{"findings": [{"file": "backend/app/routers/tasks.py", "line": 9999, "category": "x",
                                               "message": "made up"}], "summary": "x"}]))
    ctx = AgentContext.for_project(project, llm=make_llm(provider), events=EventManager())
    ctx.save_output("integration", {"ok": True})
    report = await CodeReviewAgent().run(ctx)
    assert all(f.line != 9999 for f in report.findings)
    assert any("line 9999 does not exist" in p for _, p in provider.calls if "previous answer" in p)


def test_default_workflow_includes_quality_nodes():
    ids = {n.agent_id for n in DEFAULT_WORKFLOW}
    assert {"integration", "testing", "code_review", "security", "performance"} <= ids
