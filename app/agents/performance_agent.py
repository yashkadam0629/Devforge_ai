"""Performance Agent.

- slow endpoints: real in-process latency measured in the sandbox (median of 3 requests per
  parameter-free GET endpoint), reusing the Integration agent's probe when available
- unnecessary database queries: relationship access inside loops (N+1), list endpoints that
  return every row without a limit, filters on columns that have no index
- inefficient code: blocking calls inside async endpoints, very long functions
- recommendations from the model, validated against real files/lines
"""
from __future__ import annotations

import json
import re

from pydantic import BaseModel

from app.agents.base_agent import AgentContext, BaseAgent
from app.agents.code_review_agent import number_lines
from app.agents.contracts import ArchitectureSpec, Finding, IntegrationReport, LLMFindings, PerformanceReport
from app.orchestration.agent_registry import AGENTS_BY_ID
from app.security.sandbox import SandboxUnavailable
from app.services import execution_service
from app.utils.static_analysis import python_findings, relationship_names, unpaginated_list_endpoints

SYSTEM_PROMPT = """You are the Performance agent of DevForge AI. Given measured endpoint timings and static
findings, recommend concrete optimisations (queries, indexes, pagination, caching, payload size) for this
specific code. Cite real files and lines. Do not invent measurements."""

SLOW_MS = 200.0
FILTER_COL = re.compile(r"(?:filter\(\s*(\w+)\.(\w+)\s*==|filter_by\(\s*(\w+)\s*=)")


def unindexed_filters(sources: dict[str, str], schema: dict) -> list[Finding]:
    indexed: dict[str, set[str]] = {}
    for t in schema.get("tables", []):
        indexed[t["name"]] = {c["name"] for c in t["columns"] if c.get("primary_key") or c.get("unique")
                              or c.get("index") or c.get("foreign_key")}
    all_cols = {c["name"] for t in schema.get("tables", []) for c in t["columns"]}
    any_indexed = set().union(*indexed.values()) if indexed else set()
    out = []
    for path, src in sources.items():
        for i, line in enumerate(src.splitlines(), 1):
            for m in FILTER_COL.finditer(line):
                col = m.group(2) or m.group(3)
                if col in all_cols and col not in any_indexed:
                    out.append(Finding(file=path, line=i, severity="low", category="missing-index",
                                       message=f"Query filters on '{col}', which has no index",
                                       suggestion=f"Add index=True to the {col} column (Database Engineer change request)"))
    return out


class PerformanceAgent(BaseAgent[PerformanceReport]):
    agent_id = "performance"
    name = "Performance"
    description = AGENTS_BY_ID["performance"].description
    output_model = PerformanceReport
    depends_on = ("architecture", "integration")
    dependency_models = {"architecture": ArchitectureSpec, "integration": IntegrationReport}
    system_prompt = SYSTEM_PROMPT

    async def execute(self, ctx: AgentContext, deps: dict[str, BaseModel]) -> PerformanceReport:
        arch: ArchitectureSpec = deps["architecture"]  # type: ignore[assignment]
        integ: IntegrationReport = deps["integration"]  # type: ignore[assignment]
        sources = {r: ctx.files.read(r) for r in ctx.files.list_files() if r.startswith("backend/app/") and r.endswith(".py")}
        rels = relationship_names(sources.get("backend/app/models.py", ""))
        findings: list[Finding] = []
        for path, src in sources.items():
            findings += [f for f in python_findings(path, src, relationships=rels)
                         if f.category in ("n-plus-one", "blocking-io", "complexity")]
            if "/routers/" in path:
                findings += unpaginated_list_endpoints(path, src)
        schema = json.loads(ctx.files.read("database/schema.json")) if ctx.files.exists("database/schema.json") else {}
        findings += unindexed_filters(sources, schema)

        timings, execution = list(integ.runtime), integ.execution
        if not timings:
            try:
                probe = execution_service.probe_api(ctx.project_id, [(e.method, e.path) for e in arch.api_endpoints])
                timings = probe.results if probe.ok else []
                execution = f"sandbox ({probe.exec.mode})" if probe.ok else f"app failed to start: {probe.error}"
            except SandboxUnavailable as exc:
                execution = f"skipped: {exc.message}"
        for t in timings:
            if t.get("ms", 0) > SLOW_MS:
                findings.append(Finding(file="backend/", severity="medium", category="slow-endpoint", source="runtime",
                                        message=f"{t['method']} {t['path']} took {t['ms']} ms in-process (> {SLOW_MS:.0f} ms)"))

        lengths = {p: len(s.splitlines()) for p, s in sources.items()}

        def check(r: LLMFindings) -> list[str]:
            return [f"Unknown file or line: {f.file}:{f.line}" for f in r.findings
                    if f.file not in lengths or (f.line is not None and not 1 <= f.line <= lengths[f.file])]

        code = "\n".join(f"=== {p} ===\n{number_lines(s)}" for p, s in sources.items()
                         if "/routers/" in p or p.endswith("models.py"))[:30000]
        llm = await self.ask_structured(ctx, (
            f"Measured timings (in-process, empty database): {json.dumps(timings) if timings else 'not measured'}\n\n"
            "Static findings:\n" + ("\n".join(f"- {f.file}:{f.line} {f.message}" for f in findings) or "- none")
            + f"\n\nCode:\n{code}"), LLMFindings, check=check, max_tokens=3000)
        for f in llm.findings:
            f.source = "llm"
        return PerformanceReport(findings=findings + llm.findings, endpoint_timings=timings, execution=execution,
                                 recommendations=[llm.summary] + [f"{f.file}:{f.line} {f.suggestion or f.message}"
                                                                  for f in llm.findings])

    def summarize(self, result: PerformanceReport) -> str:
        slow = sum(f.category == "slow-endpoint" for f in result.findings)
        return (f"Performance: {len(result.findings)} finding(s), {slow} slow endpoint(s), "
                f"{len(result.endpoint_timings)} endpoint(s) timed ({result.execution}).")
