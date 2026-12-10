"""Backend Developer Agent.

Implements the architecture's API contract as a FastAPI application on top of the models
written by the Database Engineer (which it must reuse, never redefine). The file plan is
derived from the architecture: config, security/auth (when any endpoint needs it),
Pydantic schemas, one router per backend module, and main.py.

Checks on every generated file (no generated code is executed in this phase):
- Python parses
- imports only the standard library, the local `app` package and approved packages
- every name imported from a local module (app.models, app.schemas, …) really exists there
After generation, the declared routes are compared with the API contract; routers missing
endpoints get one targeted regeneration, and remaining gaps are reported in
`endpoint_coverage`. A root requirements.txt is derived from the imports actually used.
"""
from __future__ import annotations

import ast
import json
import re

from pydantic import BaseModel

from app.agents.base_agent import AgentContext, BaseAgent
from app.agents.contracts import (
    ArchitectureSpec,
    CodeGenerationResult,
    DatabaseResult,
    FileArtifact,
    PlannedFile,
    RequirementsSpec,
    ResearchReport,
)
from app.orchestration.agent_registry import AGENTS_BY_ID
from app.services.code_generator import CodeGenerator
from app.utils.validators import fastapi_routes, normalize_path, third_party_imports

SYSTEM_PROMPT = """You are the Backend Developer agent of DevForge AI. You write clean, modular,
secure Python 3.11 FastAPI code with SQLAlchemy 2 and Pydantic v2: input validation, proper HTTP
status codes, HTTPException for expected errors, no secrets in code (read them from environment
variables), hashed passwords, ownership/authorization checks, and no plaintext credentials in logs.
You output ONLY the complete contents of the single file requested — no explanations, no fences."""

# import name -> pip requirement
PACKAGE_MAP = {
    "fastapi": "fastapi", "starlette": "fastapi", "pydantic": "pydantic", "sqlalchemy": "sqlalchemy",
    "uvicorn": "uvicorn[standard]", "jwt": "PyJWT", "jose": "python-jose[cryptography]",
    "passlib": "passlib[bcrypt]", "bcrypt": "bcrypt", "argon2": "argon2-cffi", "email_validator": "email-validator",
    "pydantic_settings": "pydantic-settings", "dotenv": "python-dotenv", "multipart": "python-multipart",
    "httpx": "httpx",
}
BASE_REQUIREMENTS = ["fastapi", "uvicorn[standard]", "sqlalchemy", "pydantic"]


def indirect_requirements(sources: dict[str, str]) -> list[str]:
    """Packages needed at runtime without being imported directly."""
    code = "\n".join(src for p, src in sources.items() if p.endswith(".py"))
    reqs = []
    if "EmailStr" in code:
        reqs.append("email-validator")
    if any(k in code for k in ("Form(", "UploadFile", "OAuth2PasswordRequestForm", "File(")):
        reqs.append("python-multipart")
    if "passlib" in code and "bcrypt" in code:
        reqs.append("bcrypt")
    return reqs

CONVENTIONS = """Fixed project conventions:
- The backend is the package `app` inside backend/ and runs with `cd backend && uvicorn app.main:app`.
- backend/app/database.py (already written, do NOT redefine) provides: engine, SessionLocal, Base,
  get_db (FastAPI dependency yielding a Session) and init_db().
- backend/app/models.py (already written, do NOT redefine models) provides the SQLAlchemy models shown below.
- backend/app/config.py: settings read from environment variables with safe development defaults
  (SECRET_KEY, ACCESS_TOKEN_EXPIRE_MINUTES, CORS_ORIGINS, DATABASE_URL is read in database.py).
- backend/app/schemas.py: Pydantic v2 request/response models (model_config = ConfigDict(from_attributes=True)
  for ORM responses). Never return password hashes.
- backend/app/security.py (only if auth is needed): password hashing with passlib bcrypt, JWT creation/
  verification with PyJWT (`import jwt`), OAuth2PasswordBearer(tokenUrl=<the login endpoint>),
  and a get_current_user dependency.
- Each router file defines `router = APIRouter(prefix=..., tags=[...])` and uses absolute paths
  consistent with the contract (the router prefix + decorator path must equal the contract path).
- backend/app/main.py creates the FastAPI app, adds CORS middleware, calls init_db() on startup
  (lifespan), includes every router, and finally mounts the static frontend:
  FRONTEND_DIR = Path(__file__).resolve().parents[2] / "frontend";
  app.mount("/", StaticFiles(directory=FRONTEND_DIR, html=True), name="frontend") — after the routers.
- Allowed third-party imports: {allowed}."""

FILE_PROMPT = """Write the file {path} for the "{project}" backend.

Purpose: {purpose}

{conventions}

Requirements:
{frs}

API contract (implement exactly these; method path — summary; auth; request body; response):
{endpoints}

backend/app/models.py:
{models}

All backend files:
{plan}

{related}
Return only the complete contents of {path}."""


def _snake(name: str) -> str:
    s = re.sub(r"(?<!^)(?=[A-Z])", "_", name.strip()).lower()
    s = re.sub(r"[^a-z0-9]+", "_", s).strip("_")
    return s or "api"


def module_routers(arch: ArchitectureSpec) -> dict[str, list]:
    groups: dict[str, list] = {}
    for e in arch.api_endpoints:
        groups.setdefault(_snake(e.module), []).append(e)
    return groups


def build_plan(arch: ArchitectureSpec) -> list[PlannedFile]:
    needs_auth = any(e.auth_required for e in arch.api_endpoints)
    plan = [PlannedFile(path="backend/app/__init__.py", purpose="Package marker (may be a one-line docstring)"),
            PlannedFile(path="backend/app/config.py", purpose="Environment-based settings"),
            PlannedFile(path="backend/app/schemas.py", purpose="Pydantic request/response schemas for every endpoint",
                        depends_on=["backend/app/models.py"])]
    common = ["backend/app/schemas.py", "backend/app/config.py"]
    if needs_auth:
        plan.append(PlannedFile(path="backend/app/security.py", purpose="Password hashing, JWT and current-user dependency",
                                depends_on=["backend/app/config.py", "backend/app/schemas.py"]))
        common.append("backend/app/security.py")
    plan.append(PlannedFile(path="backend/app/routers/__init__.py", purpose="Package marker"))
    routers = []
    for module, endpoints in module_routers(arch).items():
        path = f"backend/app/routers/{module}.py"
        routers.append(path)
        plan.append(PlannedFile(path=path, depends_on=common,
                                purpose=f"Router for module {module}: " + "; ".join(e.key for e in endpoints)))
    plan.append(PlannedFile(path="backend/app/main.py", depends_on=routers + ["backend/app/config.py"],
                            purpose="Application factory: CORS, startup init_db, include all routers, mount frontend"))
    return plan


def defined_names(source: str) -> set[str]:
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return set()
    names: set[str] = set()
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            names.add(node.name)
        elif isinstance(node, ast.Assign):
            names.update(t.id for t in node.targets if isinstance(t, ast.Name))
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            names.add(node.target.id)
        elif isinstance(node, (ast.Import, ast.ImportFrom)):
            names.update((a.asname or a.name).split(".")[0] for a in node.names)
    return names


def make_checker(allowed: set[str], fixed_sources: dict[str, str], planned: set[str]):
    model_classes = defined_names(fixed_sources["backend/app/models.py"]) - {"Base"}

    def check(path: str, content: str, others: dict[str, str]) -> list[str]:
        if not path.endswith(".py"):
            return []
        issues = []
        unknown = third_party_imports(content, {"app"}) - allowed
        if unknown:
            issues.append(f"Imports packages that are not allowed/installed: {sorted(unknown)}; "
                          f"use only: {sorted(allowed)}")
        sources = {**fixed_sources, **others}
        tree = ast.parse(content)
        for node in ast.walk(tree):
            if not (isinstance(node, ast.ImportFrom) and node.level == 0 and node.module
                    and (node.module == "app" or node.module.startswith("app."))):
                continue
            module_file = "backend/" + node.module.replace(".", "/") + ".py"
            package_dir = "backend/" + node.module.replace(".", "/") + "/"
            if module_file in planned or module_file in fixed_sources:
                if module_file not in sources:
                    continue  # generated later; checked when that file exists
                available = defined_names(sources[module_file])
                missing = [a.name for a in node.names if a.name != "*" and a.name not in available]
                if missing:
                    issues.append(f"from {node.module} import {', '.join(missing)}: not defined in {module_file}")
            elif any(p.startswith(package_dir) for p in planned):  # importing submodules of a package
                missing = [a.name for a in node.names if f"{package_dir}{a.name}.py" not in planned]
                if missing:
                    issues.append(f"from {node.module} import {', '.join(missing)}: no such planned module")
            else:
                issues.append(f"Imports {node.module}, which is not a planned backend module")
        if not path.endswith("schemas.py"):
            redefined = {n.name for n in tree.body if isinstance(n, ast.ClassDef)} & model_classes
            if redefined:
                issues.append(f"Redefines model classes {sorted(redefined)}; import them from app.models instead")
        return issues

    return check


def render_requirements(sources: dict[str, str]) -> str:
    used: set[str] = set()
    for path, src in sources.items():
        if path.endswith(".py"):
            used |= third_party_imports(src, {"app"})
    reqs = list(BASE_REQUIREMENTS) + indirect_requirements(sources)
    for imp in sorted(used):
        pkg = PACKAGE_MAP.get(imp, imp)
        if pkg not in reqs:
            reqs.append(pkg)
    return "# Generated by DevForge AI Backend Developer from the imports used in backend/\n" + "\n".join(reqs) + "\n"


class BackendAgent(BaseAgent[CodeGenerationResult]):
    agent_id = "backend"
    name = "Backend Developer"
    description = AGENTS_BY_ID["backend"].description
    output_model = CodeGenerationResult
    depends_on = ("project_manager", "research", "architecture", "database")
    dependency_models = {"project_manager": RequirementsSpec, "research": ResearchReport,
                         "architecture": ArchitectureSpec, "database": DatabaseResult}
    system_prompt = SYSTEM_PROMPT
    file_max_tokens = 8000

    async def execute(self, ctx: AgentContext, deps: dict[str, BaseModel]) -> CodeGenerationResult:
        req: RequirementsSpec = deps["project_manager"]  # type: ignore[assignment]
        research: ResearchReport = deps["research"]  # type: ignore[assignment]
        arch: ArchitectureSpec = deps["architecture"]  # type: ignore[assignment]

        fixed = {p: ctx.files.read(p) for p in ("backend/app/models.py", "backend/app/database.py")}
        allowed = set(PACKAGE_MAP) | {lib.python_package.replace("-", "_").split("[")[0].lower()
                                      for lib in research.libraries if lib.python_package}
        plan = build_plan(arch)
        contract = {f"{e.method} {normalize_path(e.path)}": e for e in arch.api_endpoints}
        endpoints_txt = "\n".join(
            f"- {e.key} — {e.summary}; auth: {'required' if e.auth_required else 'no'}; "
            f"body: {json.dumps(e.request_body) if e.request_body else '-'}; returns: {e.response}"
            for e in arch.api_endpoints)
        conventions = CONVENTIONS.format(allowed=", ".join(sorted(allowed)))
        frs = "\n".join(f"- {r.id} {r.title}: {r.description}" for r in req.functional_requirements)
        plan_txt = "\n".join(f"- {p.path}: {p.purpose[:200]}" for p in plan)

        def build_prompt(f: PlannedFile, done: dict[str, str], extra: str = "") -> str:
            related = "".join(f"Already written — {d}:\n{done[d][:7000]}\n\n" for d in f.depends_on if d in done)
            return FILE_PROMPT.format(path=f.path, project=ctx.project_name, purpose=f.purpose + extra,
                                      conventions=conventions, frs=frs, endpoints=endpoints_txt,
                                      models=fixed["backend/app/models.py"][:12000], plan=plan_txt, related=related)

        async def generate(prompt: str) -> str:
            return await self.ask_text(ctx, prompt, max_tokens=self.file_max_tokens, temperature=0.2)

        async def on_file(a: FileArtifact) -> None:
            await ctx.events.emit("file.generated", f"Backend Developer wrote {a.path}"
                                  + ("" if a.valid else f" ({len(a.issues)} issue(s))"),
                                  level="info" if a.valid else "warning", project_id=ctx.project_id,
                                  agent_id=self.agent_id, data=a.model_dump())

        gen = CodeGenerator(ctx.files, agent_id=self.agent_id, on_file=on_file,
                            extra_check=make_checker(allowed, fixed, {p.path for p in plan}))
        outcome = await gen.generate(plan, build_prompt, generate)

        # --- contract coverage, with one targeted regeneration per router missing endpoints
        groups = module_routers(arch)
        for module, endpoints in groups.items():
            path = f"backend/app/routers/{module}.py"
            declared = fastapi_routes(outcome.sources.get(path, ""))
            missing = [e.key for e in endpoints if f"{e.method} {normalize_path(e.path)}" not in declared]
            if not missing:
                continue
            await ctx.events.emit("agent.repairing", f"Backend Developer is adding {len(missing)} missing endpoint(s) to {path}.",
                                  level="warning", project_id=ctx.project_id, agent_id=self.agent_id,
                                  data={"missing": missing})
            planned = next(p for p in plan if p.path == path)
            extra = ("\n\nIMPORTANT: the previous version was missing these endpoints (router prefix + path must "
                     f"match exactly): {missing}. Previous version:\n{outcome.sources.get(path, '')[:10000]}")
            fix = await gen.generate([planned], lambda f, d: build_prompt(f, {**outcome.sources, **d}, extra), generate)
            outcome.sources[path] = fix.sources[path]
            outcome.artifacts = [a for a in outcome.artifacts if a.path != path] + fix.artifacts
            outcome.issues = [i for i in outcome.issues if not i.startswith(path + ":")] + fix.issues

        declared_all: set[str] = set()
        for p, src in outcome.sources.items():
            if p.startswith("backend/app/routers/") or p.endswith("main.py"):
                declared_all |= fastapi_routes(src)
        coverage = {e.key: f"{e.method} {normalize_path(e.path)}" in declared_all for e in contract.values()}
        uncovered = [k for k, ok in coverage.items() if not ok]
        if uncovered:
            outcome.issues.append(f"Endpoints not implemented: {uncovered}")

        req_artifact = gen.write_template("requirements.txt", render_requirements({**fixed, **outcome.sources}),
                                          "Python dependencies derived from backend imports")
        await on_file(req_artifact)
        return CodeGenerationResult(files=outcome.artifacts + [req_artifact], issues=outcome.issues,
                                    endpoint_coverage=coverage)

    def summarize(self, result: CodeGenerationResult) -> str:
        covered = sum(result.endpoint_coverage.values())
        bad = sum(not f.valid for f in result.files)
        return (f"Backend Developer generated {len(result.files)} files; {covered}/{len(result.endpoint_coverage)} "
                f"API endpoints implemented" + (f"; {bad} file(s) still have issues." if bad else "."))
