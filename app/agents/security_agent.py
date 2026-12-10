"""Security Agent.

- exposed secrets (keys, tokens, private keys, hardcoded credentials) in every project file
- insecure configuration (CORS wildcard + credentials, default secrets, debug, missing .env.example)
- unsafe API practices (eval/exec, shell=True, SQL string building, pickle, XSS-prone innerHTML)
- authentication/authorization: routes marked auth_required in the API contract must have an
  auth dependency; plaintext password columns; an LLM review of ownership checks
- dependency vulnerabilities: every requirement is checked against PyPI's vulnerability data
  (OSV-sourced) for the version that will actually run. If the lookup is unavailable the report
  says "unavailable" — it never claims "no vulnerabilities" without having checked.

Blocking = critical/high findings from deterministic checks or the dependency scan. These make
the node fail (blocking deployment). LLM-only findings are reported for review but do not block.
"""
from __future__ import annotations

import importlib.metadata
import re
from collections.abc import Callable

import httpx
from pydantic import BaseModel

from app.agents.base_agent import AgentContext, AgentError, BaseAgent
from app.agents.contracts import ArchitectureSpec, DependencyScan, Finding, LLMFindings, SecurityReport
from app.agents.code_review_agent import number_lines
from app.orchestration.agent_registry import AGENTS_BY_ID
from app.utils.static_analysis import find_secrets, html_findings, js_findings, python_findings, route_auth_gaps
from app.utils.validators import normalize_path

SYSTEM_PROMPT = """You are the Security agent of DevForge AI. Review authentication and authorization logic:
missing ownership checks (users reading/changing other users' data), token handling, password handling,
user enumeration, and missing input validation on security-relevant fields. Cite exact files and lines.
Report only real, exploitable problems."""

REQ_LINE = re.compile(r"^\s*([A-Za-z0-9_.\-]+)(?:\[[^\]]*\])?\s*(?:==\s*([\w.\-]+))?")
VulnLookup = Callable[[str, str], list[dict]]


class SecurityCheckFailed(AgentError):
    code = "security_failed"


def pypi_vulnerabilities(name: str, version: str) -> list[dict]:
    r = httpx.get(f"https://pypi.org/pypi/{name}/{version}/json", timeout=10)
    if r.status_code == 404:
        return []
    r.raise_for_status()
    return [{"id": v.get("id"), "aliases": v.get("aliases", []), "fixed_in": v.get("fixed_in", []),
             "summary": (v.get("summary") or v.get("details") or "")[:300]} for v in r.json().get("vulnerabilities", [])]


def requirement_versions(requirements: str) -> list[tuple[str, str | None]]:
    out = []
    for line in requirements.splitlines():
        line = line.split("#")[0].strip()
        m = REQ_LINE.match(line) if line else None
        if m:
            name, pinned = m.group(1), m.group(2)
            if pinned is None:
                try:
                    pinned = importlib.metadata.version(name)  # the version the sandbox will actually run
                except importlib.metadata.PackageNotFoundError:
                    pinned = None
            out.append((name, pinned))
    return out


def scan_dependencies(requirements: str, lookup: VulnLookup) -> DependencyScan:
    checked, vulnerable, errors = [], [], []
    for name, version in requirement_versions(requirements):
        if not version:
            errors.append(f"{name}: version unknown (not pinned and not installed)")
            continue
        try:
            vulns = lookup(name, version)
        except Exception as exc:  # network/proxy/API errors
            errors.append(f"{name}: lookup failed ({type(exc).__name__})")
            continue
        checked.append(f"{name}=={version}")
        for v in vulns:
            vulnerable.append({"package": name, "version": version, **v})
    status = "completed" if not errors else ("partial" if checked else "unavailable")
    return DependencyScan(status=status, checked=checked, vulnerable=vulnerable,
                          note="; ".join(errors)[:1000] or None)


class SecurityAgent(BaseAgent[SecurityReport]):
    agent_id = "security"
    name = "Security"
    description = AGENTS_BY_ID["security"].description
    output_model = SecurityReport
    depends_on = ("architecture", "backend")
    dependency_models = {"architecture": ArchitectureSpec}
    system_prompt = SYSTEM_PROMPT

    def __init__(self, vuln_lookup: VulnLookup | None = None):
        self.vuln_lookup = vuln_lookup or pypi_vulnerabilities

    def static_checks(self, ctx: AgentContext, arch: ArchitectureSpec) -> list[Finding]:
        findings: list[Finding] = []
        auth_routes = {f"{e.method} {normalize_path(e.path)}" for e in arch.api_endpoints if e.auth_required}
        security_categories = {"secret", "injection", "sql-injection", "deserialization", "cors", "xss"}
        for rel in ctx.files.list_files():
            if rel.startswith("documentation/"):
                continue
            src = ctx.files.read(rel)
            if rel.endswith(".py"):
                findings += [f for f in python_findings(rel, src) if f.category in security_categories]
                if rel.startswith("backend/app/routers/"):
                    findings += route_auth_gaps(rel, src, auth_routes)
                for i, line in enumerate(src.splitlines(), 1):
                    if re.search(r"""getenv\(\s*["']SECRET_KEY["']\s*,\s*["'][^"']+["']""", line):
                        findings.append(Finding(file=rel, line=i, severity="medium", category="config",
                                                message="SECRET_KEY falls back to a hardcoded default when the variable is missing",
                                                suggestion="Fail at startup in production if SECRET_KEY is not set"))
                    if re.search(r"\bdebug\s*=\s*True", line):
                        findings.append(Finding(file=rel, line=i, severity="medium", category="config",
                                                message="Debug mode enabled in code"))
            elif rel.endswith(".js"):
                findings += [f for f in js_findings(rel, src) if f.category in security_categories]
            elif rel.endswith(".html"):
                findings += [f for f in html_findings(rel, src) if f.category in security_categories]
            elif not rel.endswith((".md", ".sql")):
                findings += find_secrets(rel, src)
        if ctx.files.exists("database/schema.json"):
            schema = ctx.files.read("database/schema.json")
            for col in re.findall(r'"name":\s*"(\w*password\w*)"', schema):
                if "hash" not in col:
                    findings.append(Finding(file="database/schema.json", severity="critical", category="password-storage",
                                            message=f"Column {col} looks like a plaintext password"))
        return findings

    async def execute(self, ctx: AgentContext, deps: dict[str, BaseModel]) -> SecurityReport:
        arch: ArchitectureSpec = deps["architecture"]  # type: ignore[assignment]
        findings = self.static_checks(ctx, arch)

        requirements = ctx.files.read("requirements.txt") if ctx.files.exists("requirements.txt") else ""
        scan = scan_dependencies(requirements, self.vuln_lookup) if requirements else \
            DependencyScan(status="unavailable", note="No requirements.txt found")
        for v in scan.vulnerable:
            findings.append(Finding(file="requirements.txt", severity="high", category="vulnerable-dependency",
                                    source="scanner", message=f"{v['package']} {v['version']}: {v['id']} {v['summary'][:150]}",
                                    suggestion=f"Upgrade to {', '.join(v['fixed_in']) or 'a fixed version'}"))

        relevant = [r for r in ctx.files.list_files() if r.startswith("backend/app/") and r.endswith(".py")
                    and ("security" in r or "auth" in r or "/routers/" in r)]
        lengths = {r: len(ctx.files.read(r).splitlines()) for r in relevant}
        llm_summary = "No authentication code to review."
        if relevant:
            code = "\n".join(f"=== {r} ===\n{number_lines(ctx.files.read(r))}" for r in relevant)[:40000]

            def check(r: LLMFindings) -> list[str]:
                return [f"Unknown file or line: {f.file}:{f.line}" for f in r.findings
                        if f.file not in lengths or (f.line is not None and not 1 <= f.line <= lengths[f.file])]

            llm = await self.ask_structured(ctx, (
                f"{ctx.request_text()}\n\nEndpoints requiring auth: "
                f"{[e.key for e in arch.api_endpoints if e.auth_required] or 'none'}\n\nCode:\n{code}"),
                LLMFindings, check=check, max_tokens=4000)
            for f in llm.findings:
                f.source = "llm"
            findings += llm.findings
            llm_summary = llm.summary

        blocking = [f for f in findings if f.severity in ("critical", "high") and f.source != "llm"]
        report = SecurityReport(findings=findings, dependency_scan=scan, passed=not blocking,
                                summary=f"{len(blocking)} blocking issue(s). Dependency scan: {scan.status}. {llm_summary}")
        if blocking:
            ctx.save_output(self.agent_id, report.model_dump(mode="json"))
            raise SecurityCheckFailed(f"Security check failed: {len(blocking)} critical/high issue(s), e.g. "
                                      f"{blocking[0].file}:{blocking[0].line or ''} {blocking[0].message}",
                                      details={"blocking": [f.model_dump() for f in blocking[:20]]})
        return report

    def summarize(self, result: SecurityReport) -> str:
        return (f"Security {'passed' if result.passed else 'FAILED'}: {len(result.findings)} finding(s); dependency scan "
                f"{result.dependency_scan.status} ({len(result.dependency_scan.checked)} checked, "
                f"{len(result.dependency_scan.vulnerable)} vulnerable).")
