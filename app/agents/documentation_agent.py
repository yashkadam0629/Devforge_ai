"""Documentation Agent.

Writes README.md and documentation/{API,ARCHITECTURE,SETUP}.md.

Facts come from recorded data, not from the model:
- API reference is rendered from the generated app's real OpenAPI schema (imported in the
  sandbox); if that is not possible it falls back to the architecture's API contract and says so
- architecture, modules (with a Mermaid diagram), tables and relationships come from the
  Architect and Database Engineer outputs; environment variables are detected in the code
- test status comes from the Testing agent's last report
The model writes only the overview, feature list and usage steps, and any API path it mentions
must exist in the contract.
"""
from __future__ import annotations

import re

from pydantic import BaseModel

from app.agents.base_agent import AgentContext, BaseAgent
from app.agents.contracts import ArchitectureSpec, DocumentationReport, ReadmeContent, RequirementsSpec
from app.orchestration.agent_registry import AGENTS_BY_ID
from app.security.sandbox import SandboxApprovalRequired, SandboxUnavailable
from app.services import execution_service
from app.services.code_generator import CodeGenerator
from app.utils.validators import normalize_path

SYSTEM_PROMPT = """You are the Documentation agent of DevForge AI. Write clear, accurate documentation for end
users and developers. Describe only features that exist in the requirements and API you are given. Never
invent endpoints, settings or capabilities."""

ENV_VAR = re.compile(r"""(?:getenv|environ\.get|environ\[)\(?\s*["']([A-Z][A-Z0-9_]+)["']""")


def env_vars(files) -> list[str]:
    found = set()
    for rel in files.list_files():
        if rel.endswith(".py") and rel.startswith("backend/"):
            found |= set(ENV_VAR.findall(files.read(rel)))
    return sorted(found)


def schema_type(s: dict) -> str:
    if "$ref" in s:
        return s["$ref"].rsplit("/", 1)[-1]
    if "anyOf" in s:
        return " | ".join(schema_type(x) for x in s["anyOf"])
    if s.get("type") == "array":
        return f"array[{schema_type(s.get('items', {}))}]"
    return s.get("type", "object")


def api_from_openapi(spec: dict) -> tuple[str, int]:
    lines, count = [], 0
    for path, methods in sorted(spec.get("paths", {}).items()):
        for method, op in methods.items():
            count += 1
            lines += [f"### `{method.upper()} {path}`", "", op.get("summary") or op.get("description") or "", ""]
            params = op.get("parameters", [])
            if params:
                lines += ["| Parameter | In | Type | Required |", "|---|---|---|---|"]
                lines += [f"| `{p['name']}` | {p['in']} | {schema_type(p.get('schema', {}))} | {p.get('required', False)} |"
                          for p in params]
                lines.append("")
            body = op.get("requestBody", {}).get("content", {}).get("application/json", {}).get("schema")
            if body:
                lines += [f"**Request body:** `{schema_type(body)}`", ""]
            responses = ", ".join(f"`{code}`" + (f" {schema_type(r['content']['application/json']['schema'])}"
                                                 if r.get("content", {}).get("application/json", {}).get("schema") else "")
                                  for code, r in op.get("responses", {}).items())
            lines += [f"**Responses:** {responses}", ""]
    schemas = spec.get("components", {}).get("schemas", {})
    if schemas:
        lines += ["## Schemas", ""]
        for name, s in sorted(schemas.items()):
            if name in ("HTTPValidationError", "ValidationError"):
                continue
            req = set(s.get("required", []))
            lines += [f"### {name}", "", "| Field | Type | Required |", "|---|---|---|"]
            lines += [f"| `{f}` | {schema_type(v)} | {f in req} |" for f, v in s.get("properties", {}).items()]
            lines.append("")
    return "\n".join(lines), count


def api_from_contract(arch: ArchitectureSpec) -> tuple[str, int]:
    lines = []
    for e in arch.api_endpoints:
        lines += [f"### `{e.key}`", "", e.summary, "", f"- Authentication: {'required' if e.auth_required else 'none'}"]
        if e.request_body:
            lines.append("- Request body: " + ", ".join(f"`{k}`: {v}" for k, v in e.request_body.items()))
        lines += [f"- Response: {e.response}", ""]
    return "\n".join(lines), len(arch.api_endpoints)


class DocumentationAgent(BaseAgent[DocumentationReport]):
    agent_id = "documentation"
    name = "Documentation"
    description = AGENTS_BY_ID["documentation"].description
    output_model = DocumentationReport
    depends_on = ("project_manager", "architecture", "backend")
    dependency_models = {"project_manager": RequirementsSpec, "architecture": ArchitectureSpec}
    system_prompt = SYSTEM_PROMPT

    async def execute(self, ctx: AgentContext, deps: dict[str, BaseModel]) -> DocumentationReport:
        req: RequirementsSpec = deps["project_manager"]  # type: ignore[assignment]
        arch: ArchitectureSpec = deps["architecture"]  # type: ignore[assignment]
        name = ctx.project_name
        contract = {f"{e.method} {normalize_path(e.path)}" for e in arch.api_endpoints}
        contract_paths = {c.split(" ", 1)[1] for c in contract}

        # -- API reference
        openapi = None
        try:
            openapi = execution_service.export_openapi(ctx.project_id)
        except (SandboxApprovalRequired, SandboxUnavailable):
            openapi = None
        if openapi:
            api_md, count = api_from_openapi(openapi)
            source, note = "openapi", "Generated from the application's OpenAPI schema (the code itself)."
        else:
            api_md, count = api_from_contract(arch)
            source, note = "contract", ("Generated from the planned API contract because the app could not be "
                                        "imported in the sandbox; verify against `/docs` when running.")

        # -- README prose from the model, checked against the contract
        def check(r: ReadmeContent) -> list[str]:
            text = " ".join([r.overview, *r.features, *r.usage, *r.notes])
            bad = [u for u in re.findall(r"/api/[\w/{}\-]*", text) if normalize_path(re.sub(r"\{[^}]+\}", "{}", u))
                   not in contract_paths]
            return [f"Mentions endpoints that do not exist: {sorted(set(bad))}"] if bad else []

        prose = await self.ask_structured(ctx, (
            f"{ctx.request_text()}\n\nRequirements:\n" + "\n".join(f"- {r.title}: {r.description}"
                                                                    for r in req.functional_requirements)
            + "\n\nAPI endpoints:\n" + "\n".join(f"- {e.key}: {e.summary}" for e in arch.api_endpoints)
            + "\n\nWrite the README overview, feature list and end-user usage steps (the user opens the web UI)."),
            ReadmeContent, check=check, max_tokens=3000)

        tests = ctx.get_output("testing")
        test_line = (f"{tests['passed']}/{tests['total']} tests passed" + (f", coverage {tests['coverage_percent']}%"
                     if tests.get("coverage_percent") is not None else "") if tests and tests.get("run_id") else
                     "Tests have not been run yet.")
        envs = env_vars(ctx.files)
        db = ctx.get_output("database") or {}
        tables = [t["name"] for t in db.get("design", {}).get("tables", [])]

        readme = "\n".join([
            f"# {name}", "", prose.overview, "", "## Features", "", *[f"- {f}" for f in prose.features], "",
            "## Tech stack", "", "- Backend: Python, FastAPI, SQLAlchemy, Pydantic",
            "- Frontend: HTML, CSS and vanilla JavaScript (no build step)",
            f"- Database: {ctx.original_request.get('database', 'sqlite')} (via `DATABASE_URL`)", "",
            "## Quick start", "", "```bash", "python -m venv .venv && source .venv/bin/activate",
            "pip install -r requirements.txt", "cd backend && uvicorn app.main:app --reload", "```", "",
            "Open http://127.0.0.1:8000 for the app and http://127.0.0.1:8000/docs for the interactive API docs.", "",
            "## Usage", "", *[f"{i}. {s}" for i, s in enumerate(prose.usage, 1)], "",
            "## Tests", "", "```bash", "pip install -r requirements-dev.txt", "pytest", "```", "", f"Status: {test_line}", "",
            "## Documentation", "", "- [API reference](documentation/API.md)",
            "- [Architecture](documentation/ARCHITECTURE.md)", "- [Setup & configuration](documentation/SETUP.md)", "",
            *(["## Notes", "", *[f"- {n}" for n in prose.notes], ""] if prose.notes else []),
            "_Generated by DevForge AI._", ""])

        mermaid = ["```mermaid", "graph LR"] + [f"  {m.name.replace(' ', '_')}[{m.name}<br/><small>{m.layer}</small>]"
                                                for m in arch.modules]
        mermaid += [f"  {d.replace(' ', '_')} --> {m.name.replace(' ', '_')}" for m in arch.modules for d in m.depends_on]
        mermaid.append("```")
        architecture = "\n".join([
            f"# Architecture — {name}", "", arch.overview, "", f"**Style:** {arch.style}", "", "## Modules", "",
            *mermaid, "", "| Module | Layer | Responsibility |", "|---|---|---|",
            *[f"| {m.name} | {m.layer} | {m.responsibility} |" for m in arch.modules], "",
            "## Frontend ↔ backend", "", arch.frontend_backend_communication, "", "## Authentication", "", arch.auth_strategy, "",
            "## Data model", "", *([f"Tables: {', '.join(f'`{t}`' for t in tables)}", ""] if tables else []),
            *[f"- {r}" for r in db.get("relationships", [])], "",
            "## Project structure", "", "```", *sorted(set(ctx.files.list_files())), "```", ""])

        setup = "\n".join([
            f"# Setup — {name}", "", "## Requirements", "", "- Python 3.11+", "", "## Environment variables", "",
            "| Variable | Purpose |", "|---|---|",
            *[f"| `{v}` | {'Database connection URL (SQLite by default; use postgresql+psycopg://… in production)' if v == 'DATABASE_URL' else 'Secret used to sign tokens — set a long random value in production' if v == 'SECRET_KEY' else 'See backend/app/config.py'} |"
              for v in (envs or ["DATABASE_URL"])], "",
            "Copy `.env.example` to `.env` and fill in the values (never commit `.env`).", "",
            "## Local development", "", "```bash", "pip install -r requirements.txt -r requirements-dev.txt",
            "cd backend && uvicorn app.main:app --reload", "```", "", "## Database", "",
            "Tables are created on startup. SQL migrations for SQLite and PostgreSQL are in `database/migrations/`.", "",
            "## Docker", "", "See `deployment/` and the root `Dockerfile` / `docker-compose.yml` (written by the Deployment agent):",
            "", "```bash", "docker compose up --build", "```", ""])

        api_doc = f"# API reference — {name}\n\n_{note}_\n\nBase URL: `http://localhost:8000`\n\n{api_md}\n"
        gen = CodeGenerator(ctx.files, agent_id=self.agent_id)
        files = [gen.write_template("README.md", readme, "Project README"),
                 gen.write_template("documentation/API.md", api_doc, f"API reference ({source})"),
                 gen.write_template("documentation/ARCHITECTURE.md", architecture, "Architecture documentation"),
                 gen.write_template("documentation/SETUP.md", setup, "Setup and environment")]
        for f in files:
            await ctx.events.emit("file.generated", f"Documentation Agent wrote {f.path}", project_id=ctx.project_id,
                                  agent_id=self.agent_id)
        return DocumentationReport(files=files, api_source=source, endpoints_documented=count)

    def summarize(self, result: DocumentationReport) -> str:
        return (f"Documentation generated: {len(result.files)} files, {result.endpoints_documented} endpoints "
                f"documented from the {'real OpenAPI schema' if result.api_source == 'openapi' else 'API contract'}.")
