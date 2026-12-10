"""Project-level execution on top of the sandbox: approval checks, pytest runs with JUnit
parsing and failure classification, and runtime probes of the generated API.

Every run happens in a fresh copy of the workspace (optionally with file overrides, which
is how the Debugging agent tests a fix in isolation before committing it).
"""
from __future__ import annotations

import json
import re
import shutil
import uuid
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from pathlib import Path

from app.config.settings import get_settings
from app.database.database import session_scope
from app.database.models import ErrorCategory, Project, TestResult
from app.database.repositories import MemoryRepository
from app.security import sandbox
from app.security.sandbox import ExecResult, SandboxApprovalRequired

SANDBOX_NS = "sandbox"
JUNIT = ".devforge_junit.xml"

PROBE_SCRIPT = r'''
import json, sys, time
sys.path.insert(0, "backend")
from fastapi.testclient import TestClient
from app.main import app
endpoints = json.loads(sys.argv[1])
out = []
with TestClient(app, raise_server_exceptions=False) as c:
    t = time.perf_counter(); r = c.get("/")
    out.append({"method": "GET", "path": "/", "status": r.status_code, "ms": round((time.perf_counter() - t) * 1000, 2),
                "html": "<html" in r.text.lower()})
    for method, path in endpoints:
        if method != "GET" or "{" in path:
            continue
        samples = []
        for _ in range(3):
            t = time.perf_counter(); r = c.get(path); samples.append((time.perf_counter() - t) * 1000)
        out.append({"method": method, "path": path, "status": r.status_code, "ms": round(sorted(samples)[1], 2)})
print("__PROBE__" + json.dumps(out))
'''


@dataclass
class TestCase:
    __test__ = False
    nodeid: str
    outcome: str  # passed | failed | error | skipped
    duration_ms: int
    message: str = ""
    category: ErrorCategory | None = None


@dataclass
class TestRun:
    __test__ = False
    run_id: str
    cases: list[TestCase]
    exec: ExecResult
    collection_error: str | None = None
    coverage: float | None = None

    @property
    def counts(self) -> dict[str, int]:
        c = {"total": len(self.cases), "passed": 0, "failed": 0, "error": 0, "skipped": 0}
        for t in self.cases:
            c[t.outcome] += 1
        return c

    @property
    def failures(self) -> list[TestCase]:
        return [t for t in self.cases if t.outcome in ("failed", "error")]


@dataclass
class ProbeResult:
    ok: bool
    results: list[dict] = field(default_factory=list)
    error: str | None = None
    exec: ExecResult | None = None


# ------------------------------------------------------------------ approval
def host_approved(project_id: str) -> bool:
    with session_scope() as db:
        return bool(MemoryRepository(db).get_namespace(project_id, SANDBOX_NS).get("host_approved"))


def set_host_approval(project_id: str, approved: bool) -> None:
    with session_scope() as db:
        MemoryRepository(db).set(project_id, SANDBOX_NS, "host_approved", approved)
        MemoryRepository(db).set(project_id, SANDBOX_NS, "host_declined", not approved)


def host_declined(project_id: str) -> bool:
    with session_scope() as db:
        return bool(MemoryRepository(db).get_namespace(project_id, SANDBOX_NS).get("host_declined"))


def ensure_can_execute(project_id: str) -> str:
    mode = sandbox.resolve_mode()
    if mode == "host" and host_declined(project_id):
        raise sandbox.SandboxUnavailable("You declined host execution for this project and Docker is not available")
    if mode == "disabled":
        raise sandbox.SandboxUnavailable("Code execution is disabled by configuration (SANDBOX_MODE=disabled)")
    if mode == "host" and not get_settings().sandbox_auto_approve_host and not host_approved(project_id):
        info = sandbox.describe()
        raise SandboxApprovalRequired(
            "Docker is not available, so generated code would run directly on this machine "
            f"({'network disabled' if info['network_isolation'] else 'WITH network access'}, "
            f"{'CPU/memory/time limits' if info['resource_limits'] else 'time limit only (no CPU/memory limits on this OS)'}, "
            "in a temporary copy of the project). Approve host execution for this project to continue.",
            details=info)
    return mode


def workspace_of(project_id: str) -> Path:
    with session_scope() as db:
        return Path(db.get(Project, project_id).workspace_path)


# ------------------------------------------------------------------ classification
def classify(nodeid: str, message: str) -> ErrorCategory:
    text = f"{nodeid} {message}".lower()
    if any(k in text for k in ("modulenotfounderror", "importerror", "syntaxerror", "nameerror", "collection")):
        return ErrorCategory.CRITICAL
    if any(k in text for k in ("auth", "token", "password", "permission", "401", "403", "security")):
        return ErrorCategory.SECURITY
    if any(k in text for k in ("timeout", "too slow", "performance", "latency")):
        return ErrorCategory.PERFORMANCE
    if any(k in text for k in ("frontend", "html", "browser", "playwright", " ui", "page")):
        return ErrorCategory.UI
    if any(k in text for k in ("404", "405", "not found", "integration", "connection", "cors")):
        return ErrorCategory.INTEGRATION
    return ErrorCategory.FUNCTIONAL


def parse_junit(xml_text: str) -> list[TestCase]:
    cases = []
    root = ET.fromstring(xml_text)
    for tc in root.iter("testcase"):
        classname, name = tc.get("classname", ""), tc.get("name", "")
        parts = classname.split(".")
        module = "/".join(parts) + ".py" if parts and parts[0] else ""
        # classname "tests.test_api" -> tests/test_api.py ; "tests.test_api.TestX" -> class inside module
        if module and not re.search(r"/test_[^/]*\.py$|/[^/]*_test\.py$", module) and len(parts) > 1:
            module = "/".join(parts[:-1]) + ".py::" + parts[-1]
        nodeid = f"{module}::{name}" if module else name
        outcome, message = "passed", ""
        for tag in ("failure", "error", "skipped"):
            el = tc.find(tag)
            if el is not None:
                outcome = {"failure": "failed", "error": "error", "skipped": "skipped"}[tag]
                message = ((el.get("message") or "") + "\n" + (el.text or "")).strip()
                break
        t = TestCase(nodeid, outcome, int(float(tc.get("time", "0")) * 1000), message[:8000])
        if outcome in ("failed", "error"):
            t.category = classify(nodeid, message)
        cases.append(t)
    return cases


# ------------------------------------------------------------------ runs
COVERAGE_JSON = ".devforge_coverage.json"


def coverage_supported() -> bool:
    import importlib.util

    return importlib.util.find_spec("pytest_cov") is not None


def run_pytest(project_id: str, *, targets: list[str] | None = None, overrides: dict[str, str] | None = None,
               record: bool = True, coverage: bool = False) -> TestRun:
    mode = ensure_can_execute(project_id)
    copy = sandbox.prepare_copy(workspace_of(project_id), overrides)
    try:
        argv = ["{python}", "-m", "pytest", "-q", "-p", "no:cacheprovider", f"--junitxml={JUNIT}",
                "-o", "junit_family=xunit2", "--rootdir", "."]
        if coverage and coverage_supported():
            argv += ["--cov=app", f"--cov-report=json:{COVERAGE_JSON}"]
        argv += targets or ["tests"]
        result = sandbox.run(argv, copy, read_back=(JUNIT, COVERAGE_JSON), mode=mode)
    finally:
        shutil.rmtree(copy, ignore_errors=True)
    run_id = uuid.uuid4().hex
    cases: list[TestCase] = []
    collection_error = None
    if JUNIT in result.files:
        try:
            cases = parse_junit(result.files[JUNIT])
        except ET.ParseError as exc:
            collection_error = f"Could not parse test report: {exc}"
    if result.timed_out:
        collection_error = f"Test run timed out after {get_settings().execution_timeout_seconds}s"
    elif not cases and result.exit_code not in (0, 5):
        collection_error = (result.stdout + "\n" + result.stderr).strip()[-4000:] or "pytest failed before running tests"
    if collection_error and not cases:
        cases = [TestCase("pytest::collection", "error", 0, collection_error, classify("collection", collection_error))]
    run = TestRun(run_id, cases, result, collection_error)
    if COVERAGE_JSON in result.files:
        try:
            run.coverage = round(json.loads(result.files[COVERAGE_JSON])["totals"]["percent_covered"], 1)
        except (KeyError, ValueError):
            pass
    if record:
        with session_scope() as db:
            for c in cases:
                db.add(TestResult(project_id=project_id, run_id=run_id, test_name=c.nodeid[:500], outcome=c.outcome,
                                  duration_ms=c.duration_ms, message=c.message or None, category=c.category))
    return run


def probe_api(project_id: str, endpoints: list[tuple[str, str]], overrides: dict[str, str] | None = None) -> ProbeResult:
    mode = ensure_can_execute(project_id)
    copy = sandbox.prepare_copy(workspace_of(project_id), overrides)
    try:
        result = sandbox.run(["{python}", "-c", PROBE_SCRIPT, json.dumps(endpoints)], copy, mode=mode, timeout=60)
    finally:
        shutil.rmtree(copy, ignore_errors=True)
    marker = next((l for l in result.stdout.splitlines() if l.startswith("__PROBE__")), None)
    if marker is None:
        tail = (result.stderr or result.stdout).strip().splitlines()
        return ProbeResult(False, error="\n".join(tail[-15:]) or "application failed to start", exec=result)
    return ProbeResult(True, json.loads(marker[len("__PROBE__"):]), exec=result)


OPENAPI_SCRIPT = r"""
import json, sys
sys.path.insert(0, "backend")
from app.main import app
print("__OPENAPI__" + json.dumps(app.openapi()))
"""


def export_openapi(project_id: str) -> dict | None:
    """Import the generated app in the sandbox and return its real OpenAPI schema (None if it fails)."""
    mode = ensure_can_execute(project_id)
    copy = sandbox.prepare_copy(workspace_of(project_id))
    try:
        result = sandbox.run(["{python}", "-c", OPENAPI_SCRIPT], copy, mode=mode, timeout=60)
    finally:
        shutil.rmtree(copy, ignore_errors=True)
    line = next((l for l in result.stdout.splitlines() if l.startswith("__OPENAPI__")), None)
    return json.loads(line[len("__OPENAPI__"):]) if line else None
