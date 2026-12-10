"""System Architect Agent.

Designs modules, the folder structure of the generated project, frontend/backend
communication, the REST API contract, entity outlines and Python dependencies.
Its API contract is what the Frontend and Backend agents build against.
"""
from __future__ import annotations

from pydantic import BaseModel

from app.agents.base_agent import AgentContext, BaseAgent
from app.agents.contracts import ArchitectureSpec, RequirementsSpec, ResearchReport
from app.orchestration.agent_registry import AGENTS_BY_ID
from app.security.path_validator import validate_relative_path
from app.utils.exceptions import SecurityViolation
from app.utils.validators import mentions_js_framework

ROOT_DIRS = {"frontend", "backend", "database", "tests", "documentation", "deployment"}
ROOT_FILES = {"README.md", "requirements.txt", ".env.example", "Dockerfile", "docker-compose.yml", ".gitignore"}

SYSTEM_PROMPT = """You are the System Architect agent of DevForge AI. You design clean, modular,
production-minded architectures that specialised agents will implement exactly as specified, so be
precise and internally consistent. Prefer simple, reliable designs over clever ones."""

PROMPT = """Design the architecture for this project.

{request}

Requirements:
{frs}
Non-functional:
{nfrs}
User roles: {roles}

Technology decisions from research:
{tech}

Mandatory conventions for the generated project:
- Backend: FastAPI package at backend/app/ with backend/app/main.py as the entry point; routers in
  backend/app/routers/, Pydantic schemas in backend/app/schemas.py, SQLAlchemy models in
  backend/app/models.py and the session setup in backend/app/database.py.
- The backend serves the frontend folder as static files; the frontend calls the API with fetch().
- Frontend: plain HTML pages in frontend/, styles in frontend/css/, scripts in frontend/js/.
  No JavaScript frameworks, no build step.
- Tests in tests/, docs in documentation/, deployment files in deployment/.
- Every API path starts with /api/. Use REST conventions; path params like /api/tasks/{{task_id}}.
- folder_structure lists files (not just folders) with paths relative to the project root.
- Every endpoint's `module` must be the name of one of your backend modules."""


def check_architecture(spec: ArchitectureSpec, *, allow_framework: bool = False) -> list[str]:
    issues: list[str] = []
    names = [m.name for m in spec.modules]
    module_set = set(names)
    if len(module_set) != len(names):
        issues.append("Module names must be unique")
    for m in spec.modules:
        bad = [d for d in m.depends_on if d not in module_set]
        if bad:
            issues.append(f"Module {m.name} depends on unknown modules {bad}")

    seen = set()
    for e in spec.api_endpoints:
        if not e.path.startswith("/api/"):
            issues.append(f"Endpoint {e.key} must start with /api/")
        if e.key in seen:
            issues.append(f"Duplicate endpoint {e.key}")
        seen.add(e.key)
        if e.module not in module_set:
            issues.append(f"Endpoint {e.key} references unknown module {e.module!r}")

    has_front = has_back = False
    for path in spec.folder_structure:
        try:
            norm = str(validate_relative_path(path.rstrip("/")))
        except SecurityViolation as exc:
            issues.append(f"Invalid path {path!r}: {exc.message}")
            continue
        top = norm.split("/")[0]
        if "/" not in norm and norm in ROOT_FILES:
            continue
        if top not in ROOT_DIRS:
            issues.append(f"Path {path!r} must live under one of {sorted(ROOT_DIRS)}")
        has_front |= top == "frontend"
        has_back |= norm.startswith("backend/app/")
    if not has_front:
        issues.append("folder_structure has no frontend/ files")
    if not has_back:
        issues.append("folder_structure has no backend/app/ files")
    if "backend/app/main.py" not in {p.strip("/") for p in spec.folder_structure}:
        issues.append("folder_structure must include backend/app/main.py")

    if not allow_framework:
        text = " ".join([spec.frontend_backend_communication, spec.style] +
                        [m.responsibility for m in spec.modules if m.layer == "frontend"])
        frameworks = mentions_js_framework(text)
        if frameworks:
            issues.append(f"Frontend must be plain HTML/CSS/vanilla JS, but the design mentions {frameworks}")
    return issues


class ArchitectureAgent(BaseAgent[ArchitectureSpec]):
    agent_id = "architecture"
    name = "System Architect"
    description = AGENTS_BY_ID["architecture"].description
    output_model = ArchitectureSpec
    depends_on = ("project_manager", "research")
    dependency_models = {"project_manager": RequirementsSpec, "research": ResearchReport}
    system_prompt = SYSTEM_PROMPT

    async def execute(self, ctx: AgentContext, deps: dict[str, BaseModel]) -> ArchitectureSpec:
        req: RequirementsSpec = deps["project_manager"]  # type: ignore[assignment]
        research: ResearchReport = deps["research"]  # type: ignore[assignment]
        allow_framework = ctx.original_request.get("frontend", "html-css-vanilla-js") != "html-css-vanilla-js"
        prompt = PROMPT.format(
            request=ctx.request_text(),
            frs="\n".join(f"- {r.id} {r.title}: {r.description}" for r in req.functional_requirements),
            nfrs="\n".join(f"- {r.id} {r.title}: {r.description}" for r in req.non_functional_requirements) or "- none",
            roles=", ".join(req.user_roles) or "single user type",
            tech="\n".join(f"- {r.category}: {r.choice} — {r.rationale}" for r in research.recommendations),
        )
        spec = await self.ask_structured(ctx, prompt, ArchitectureSpec,
                                         check=lambda s: check_architecture(s, allow_framework=allow_framework),
                                         max_tokens=8000)
        ctx.remember("architecture", "api_contract", [e.model_dump() for e in spec.api_endpoints])
        return spec

    def summarize(self, result: ArchitectureSpec) -> str:
        return (f"Architecture Agent completed the system design: {len(result.modules)} modules, "
                f"{len(result.api_endpoints)} API endpoints, {len(result.folder_structure)} planned files.")
