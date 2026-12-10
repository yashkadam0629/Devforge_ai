"""Integration Agent.

Connects frontend and backend and finds integration failures:
1. static: every API call in the frontend JavaScript (method + path) must match a route
   the backend actually declares; main.py must include every router and serve the frontend
2. runtime: the app is started in the sandbox and probed (index page + every parameter-free
   GET endpoint must answer without a 5xx)
3. fix: mismatched frontend calls / missing router registrations get one targeted fix by the
   owning developer agent, then everything is re-checked
External APIs that need credentials are listed, never called (that needs user approval).
"""
from __future__ import annotations

import ast

from pydantic import BaseModel

from app.agents.base_agent import AgentContext, BaseAgent
from app.agents.backend_agent import SYSTEM_PROMPT as BACKEND_SYSTEM
from app.agents.contracts import ArchitectureSpec, CodeGenerationResult, Finding, IntegrationReport, ResearchReport
from app.agents.frontend_agent import SYSTEM_PROMPT as FRONTEND_SYSTEM
from app.orchestration.agent_registry import AGENTS_BY_ID
from app.security.sandbox import SandboxUnavailable
from app.services import execution_service
from app.services.code_generator import CodeGenerator
from app.utils.static_analysis import frontend_api_calls
from app.utils.validators import fastapi_routes, normalize_path, validate_file


def backend_routes(files) -> set[str]:
    routes: set[str] = set()
    for rel in files.list_files():
        if rel.startswith("backend/app/") and rel.endswith(".py"):
            routes |= fastapi_routes(files.read(rel))
    return routes


def route_matches(call: tuple[str, str], routes: set[str]) -> bool:
    method, path = call
    return f"{method} {path}" in routes


def main_py_findings(files) -> list[Finding]:
    if not files.exists("backend/app/main.py"):
        return [Finding(file="backend/app/main.py", severity="critical", category="integration", message="main.py is missing")]
    src = files.read("backend/app/main.py")
    out = []
    routers = [r.rsplit("/", 1)[1][:-3] for r in files.list_files()
               if r.startswith("backend/app/routers/") and r.endswith(".py") and not r.endswith("__init__.py")]
    try:
        tree = ast.parse(src)
    except SyntaxError:
        return [Finding(file="backend/app/main.py", severity="critical", category="syntax", message="main.py does not parse")]
    included = {ast.unparse(n.args[0]) for n in ast.walk(tree) if isinstance(n, ast.Call)
                and getattr(n.func, "attr", "") == "include_router" and n.args}
    for r in routers:
        if not any(i == f"{r}.router" or i.startswith(f"{r}_router") or i == f"{r}_router" or i.endswith(f"{r}.router")
                   for i in included):
            out.append(Finding(file="backend/app/main.py", severity="high", category="integration",
                               message=f"Router '{r}' is never included with app.include_router()",
                               suggestion=f"Import app.routers.{r} and include {r}.router"))
    if "StaticFiles" not in src:
        out.append(Finding(file="backend/app/main.py", severity="high", category="integration",
                           message="The frontend is not served (no StaticFiles mount)"))
    return out


class IntegrationAgent(BaseAgent[IntegrationReport]):
    agent_id = "integration"
    name = "Integration"
    description = AGENTS_BY_ID["integration"].description
    output_model = IntegrationReport
    depends_on = ("architecture", "frontend", "backend")
    dependency_models = {"architecture": ArchitectureSpec, "frontend": CodeGenerationResult,
                         "backend": CodeGenerationResult}
    system_prompt = FRONTEND_SYSTEM

    def analyse(self, ctx: AgentContext) -> tuple[list[str], set[str], list[Finding]]:
        routes = backend_routes(ctx.files)
        calls, findings = [], []
        for rel in ctx.files.list_files():
            if rel.startswith("frontend/") and rel.endswith(".js"):
                for method, path, line in frontend_api_calls(ctx.files.read(rel)):
                    calls.append(f"{method} {path}")
                    if not route_matches((method, path), routes):
                        same_path = sorted(r for r in routes if r.split(" ", 1)[1] == path)
                        msg = (f"Frontend calls {method} {path} but the backend only allows {', '.join(same_path)}"
                               if same_path else f"Frontend calls {method} {path}, which no backend route serves")
                        findings.append(Finding(file=rel, line=line, severity="high", category="integration",
                                                message=msg, suggestion="Call an existing endpoint"))
        findings += main_py_findings(ctx.files)
        return sorted(set(calls)), routes, findings

    async def execute(self, ctx: AgentContext, deps: dict[str, BaseModel]) -> IntegrationReport:
        arch: ArchitectureSpec = deps["architecture"]  # type: ignore[assignment]
        calls, routes, findings = self.analyse(ctx)
        fixed: list[str] = []
        if findings:
            fixed = await self._fix(ctx, findings, routes)
            if fixed:
                calls, routes, findings = self.analyse(ctx)

        unused = {f"{e.method} {normalize_path(e.path)}" for e in arch.api_endpoints} - set(calls)
        for key in sorted(unused):
            findings.append(Finding(file="frontend/", severity="info", category="coverage",
                                    message=f"{key} is implemented but not used by the frontend"))
        research = ctx.get_output("research")
        if research:
            for api in ResearchReport.model_validate(research).external_apis:
                if api.requires_credentials:
                    findings.append(Finding(file="(external)", severity="info", category="external-api",
                                            message=f"{api.name} needs credentials; not called until you provide and approve them"))

        runtime, runtime_error, execution = [], None, "skipped"
        get_endpoints = [(e.method, e.path) for e in arch.api_endpoints if e.method == "GET" and "{" not in e.path]
        try:
            probe = execution_service.probe_api(ctx.project_id, get_endpoints)
            execution = f"sandbox ({probe.exec.mode}{', no network' if probe.exec.network_isolated else ''})"
            if probe.ok:
                runtime = probe.results
                for r in runtime:
                    if r["status"] >= 500:
                        findings.append(Finding(file="backend/", severity="high", category="runtime", source="runtime",
                                                message=f"{r['method']} {r['path']} returned HTTP {r['status']}"))
                if runtime and runtime[0]["path"] == "/" and not runtime[0].get("html"):
                    findings.append(Finding(file="backend/app/main.py", severity="high", category="integration",
                                            source="runtime", message="GET / does not return the frontend HTML"))
            else:
                runtime_error = probe.error
                findings.append(Finding(file="backend/app/main.py", severity="critical", category="runtime",
                                        source="runtime", message="The application failed to start",
                                        suggestion=(probe.error or "")[-500:]))
        except SandboxUnavailable as exc:
            execution = f"skipped: {exc.message}"

        blocking = [f for f in findings if f.severity in ("critical", "high")]
        return IntegrationReport(frontend_calls=calls, backend_routes=sorted(routes), mismatches=findings,
                                 runtime=runtime, runtime_error=runtime_error, execution=execution,
                                 fixed_files=fixed, ok=not blocking)

    async def _fix(self, ctx: AgentContext, findings: list[Finding], routes: set[str]) -> list[str]:
        by_file: dict[str, list[Finding]] = {}
        for f in findings:
            if f.severity in ("high", "critical") and f.file.endswith((".js", "main.py")):
                by_file.setdefault(f.file, []).append(f)
        fixed = []
        route_list = "\n".join(f"- {r}" for r in sorted(routes))
        for path, items in by_file.items():
            backend = path.endswith(".py")

            async def generate(prompt: str, backend=backend) -> str:
                return await self.ask_text(ctx, prompt, system=BACKEND_SYSTEM if backend else FRONTEND_SYSTEM,
                                           max_tokens=8000, temperature=0.1)

            def check(p, content, _o, items=items, backend=backend):
                if backend:
                    return []
                still = [f"{m} {u}" for m, u, _ in frontend_api_calls(content) if f"{m} {u}" not in routes]
                return [f"Still calls endpoints that do not exist: {still}"] if still else []

            gen = CodeGenerator(ctx.files, agent_id=self.agent_id, extra_check=check)
            instructions = ("Fix these integration problems:\n" + "\n".join(f"- line {f.line}: {f.message}" for f in items)
                            + f"\n\nRoutes the backend really serves (path params shown as {{}}):\n{route_list}")
            _, artifact = await gen.modify(path, instructions, generate)
            if artifact.valid and not validate_file(path, ctx.files.read(path)):
                fixed.append(path)
                await ctx.events.emit("file.modified", f"Integration fixed {len(items)} problem(s) in {path}",
                                      project_id=ctx.project_id, agent_id=self.agent_id)
        return fixed

    def summarize(self, result: IntegrationReport) -> str:
        bad = [f for f in result.mismatches if f.severity in ("critical", "high")]
        return (f"Integration {'passed' if result.ok else 'found ' + str(len(bad)) + ' blocking problem(s)'}: "
                f"{len(result.frontend_calls)} frontend calls checked against {len(result.backend_routes)} routes; "
                f"runtime check {result.execution}." + (f" Fixed {len(result.fixed_files)} file(s)." if result.fixed_files else ""))
