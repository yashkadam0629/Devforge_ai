"""Structured input/output contracts shared between agents.

Every agent output is a Pydantic model. The LLM is asked to return JSON matching these
schemas, the result is validated, and then each agent runs its own semantic checks
(cross-references, cycles, colour formats, …) before anything is accepted.
"""
from __future__ import annotations

import re
from typing import Literal

from pydantic import BaseModel, Field, field_validator

HEX = re.compile(r"^#(?:[0-9a-fA-F]{3}){1,2}$")
IDENT = re.compile(r"^[a-z][a-z0-9_]*$")


# --------------------------------------------------------------------------- Project Manager
class Requirement(BaseModel):
    id: str = Field(description="Short id such as FR-1 or NFR-2")
    title: str
    description: str
    priority: Literal["must", "should", "could"] = "must"


class ClarificationQuestion(BaseModel):
    question: str
    why_it_matters: str
    default_assumption: str = Field(description="What the agents will assume if the user does not answer")


class PlannedTask(BaseModel):
    id: str = Field(description="Short unique id such as T1")
    title: str
    description: str
    agent_id: str = Field(description="One of the DevForge agent ids")
    depends_on: list[str] = Field(default_factory=list, description="Ids of tasks that must finish first")
    priority: int = Field(default=50, ge=1, le=100, description="1 = most urgent")
    complexity: Literal["low", "medium", "high"] = "medium"


class Milestone(BaseModel):
    id: str
    name: str
    description: str
    task_ids: list[str] = Field(default_factory=list)


class RequirementsSpec(BaseModel):
    summary: str
    app_type: str
    user_roles: list[str] = Field(default_factory=list)
    functional_requirements: list[Requirement] = Field(min_length=1)
    non_functional_requirements: list[Requirement] = Field(default_factory=list)
    missing_information: list[ClarificationQuestion] = Field(default_factory=list)
    assumptions: list[str] = Field(default_factory=list)
    tasks: list[PlannedTask] = Field(min_length=1)
    milestones: list[Milestone] = Field(default_factory=list)


# --------------------------------------------------------------------------- Research
class SourceRef(BaseModel):
    id: str
    source: str
    title: str
    score: float


class TechRecommendation(BaseModel):
    category: Literal["backend_framework", "database", "frontend", "authentication", "library",
                      "testing", "deployment", "other"]
    choice: str
    rationale: str
    alternatives: list[str] = Field(default_factory=list)
    citations: list[str] = Field(default_factory=list, description="Ids of knowledge-base excerpts that support this")
    verified: bool = Field(default=False, description="Set by the agent: true only if a citation is valid")


class ExternalAPI(BaseModel):
    name: str
    purpose: str
    requires_credentials: bool = True
    paid: bool = False


class Library(BaseModel):
    name: str
    purpose: str
    python_package: str | None = None


class TechnicalChallenge(BaseModel):
    title: str
    description: str
    mitigation: str


class Feasibility(BaseModel):
    rating: Literal["high", "medium", "low"]
    notes: str


class ResearchReport(BaseModel):
    recommendations: list[TechRecommendation] = Field(min_length=1)
    external_apis: list[ExternalAPI] = Field(default_factory=list)
    libraries: list[Library] = Field(default_factory=list)
    technical_challenges: list[TechnicalChallenge] = Field(default_factory=list)
    feasibility: Feasibility
    sources: list[SourceRef] = Field(default_factory=list, description="Filled by the agent, not the model")
    unverified_note: str | None = None


# --------------------------------------------------------------------------- Architecture
class Module(BaseModel):
    name: str
    layer: Literal["frontend", "backend", "database", "shared"]
    responsibility: str
    depends_on: list[str] = Field(default_factory=list)


class Endpoint(BaseModel):
    method: Literal["GET", "POST", "PUT", "PATCH", "DELETE"]
    path: str = Field(description="Must start with /api/")
    summary: str
    module: str
    auth_required: bool = False
    request_body: dict[str, str] | None = Field(default=None, description="field -> type")
    response: str = Field(description="Short description of the response body")

    @field_validator("method", mode="before")
    @classmethod
    def _upper(cls, v):
        return v.upper() if isinstance(v, str) else v

    @property
    def key(self) -> str:
        return f"{self.method} {self.path}"


class EntityOutline(BaseModel):
    name: str
    description: str
    relationships: list[str] = Field(default_factory=list)


class ArchitectureSpec(BaseModel):
    overview: str
    style: str
    modules: list[Module] = Field(min_length=1)
    folder_structure: list[str] = Field(min_length=1, description="Relative file/folder paths of the generated project")
    api_endpoints: list[Endpoint] = Field(min_length=1)
    entities: list[EntityOutline] = Field(default_factory=list)
    frontend_backend_communication: str
    auth_strategy: str
    python_dependencies: list[str] = Field(default_factory=list)


# --------------------------------------------------------------------------- UI/UX
class Palette(BaseModel):
    primary: str
    secondary: str
    background: str
    surface: str
    text: str
    muted: str
    success: str
    warning: str
    danger: str

    @field_validator("*")
    @classmethod
    def _hex(cls, v: str) -> str:
        if not HEX.match(v):
            raise ValueError(f"{v!r} is not a hex colour like #1a2b3c")
        return v.lower()


class Typography(BaseModel):
    font_family: str
    heading_font: str | None = None
    base_size_px: int = Field(ge=12, le=20)
    scale: list[int] = Field(default_factory=lambda: [12, 14, 16, 20, 24, 32])


class NavItem(BaseModel):
    label: str
    page_id: str


class Page(BaseModel):
    id: str
    title: str
    filename: str = Field(description="e.g. index.html")
    purpose: str
    layout: str
    sections: list[str] = Field(default_factory=list)
    components: list[str] = Field(default_factory=list)
    api_endpoints: list[str] = Field(default_factory=list, description='Endpoint keys like "GET /api/tasks"')
    auth_required: bool = False

    @field_validator("filename")
    @classmethod
    def _html(cls, v: str) -> str:
        if not re.fullmatch(r"[a-z0-9_\-]+\.html", v):
            raise ValueError("filename must be a lowercase .html file name with no folders")
        return v


class Component(BaseModel):
    name: str
    description: str
    states: list[str] = Field(default_factory=list)


class Responsive(BaseModel):
    breakpoints: dict[str, int]
    strategy: str


class UISpec(BaseModel):
    design_principles: list[str] = Field(default_factory=list)
    palette: Palette
    typography: Typography
    navigation: list[NavItem] = Field(min_length=1)
    pages: list[Page] = Field(min_length=1)
    components: list[Component] = Field(default_factory=list)
    responsive: Responsive


# --------------------------------------------------------------------------- Database
ColumnType = Literal["integer", "string", "text", "boolean", "float", "numeric", "datetime", "date", "json"]


class Column(BaseModel):
    name: str
    type: ColumnType
    length: int | None = Field(default=None, ge=1, le=10_000)
    primary_key: bool = False
    nullable: bool = True
    unique: bool = False
    index: bool = False
    default: str | int | float | bool | None = None
    foreign_key: str | None = Field(default=None, description='"table.column"')

    @field_validator("name")
    @classmethod
    def _ident(cls, v: str) -> str:
        if not IDENT.match(v):
            raise ValueError(f"column name {v!r} must be snake_case")
        return v


class Table(BaseModel):
    name: str
    description: str
    columns: list[Column] = Field(min_length=1)

    @field_validator("name")
    @classmethod
    def _ident(cls, v: str) -> str:
        if not IDENT.match(v):
            raise ValueError(f"table name {v!r} must be snake_case")
        return v


class QueryExample(BaseModel):
    name: str
    description: str
    sql: str


class DatabaseDesign(BaseModel):
    tables: list[Table] = Field(min_length=1)
    notes: list[str] = Field(default_factory=list)
    example_queries: list[QueryExample] = Field(default_factory=list)


# --------------------------------------------------------------------------- Code generation
class PlannedFile(BaseModel):
    path: str = Field(description="Path relative to the project root")
    purpose: str
    depends_on: list[str] = Field(default_factory=list, description="Other planned files this one uses")


class FilePlan(BaseModel):
    files: list[PlannedFile] = Field(min_length=1)


class FileArtifact(BaseModel):
    path: str
    version: int
    size_bytes: int
    sha256: str
    valid: bool
    issues: list[str] = Field(default_factory=list)
    generated_by: Literal["llm", "template"] = "llm"


class CodeGenerationResult(BaseModel):
    files: list[FileArtifact]
    issues: list[str] = Field(default_factory=list)
    endpoint_coverage: dict[str, bool] = Field(default_factory=dict)


class DatabaseResult(BaseModel):
    design: DatabaseDesign
    relationships: list[str]
    files: list[FileArtifact]


# --------------------------------------------------------------------------- Change requests
class FileChange(BaseModel):
    path: str
    action: Literal["modify", "create"]
    owner: Literal["frontend", "backend"]
    instructions: str = Field(description="Precise instructions for this file only")


class ChangePlan(BaseModel):
    summary: str
    reasoning: str
    database_change: str | None = Field(default=None, description="Additive schema change needed, or null")
    new_endpoints: list[Endpoint] = Field(default_factory=list)
    file_changes: list[FileChange] = Field(default_factory=list)
    risk: Literal["low", "medium", "high"] = "low"
    major_architecture_change: bool = False


# --------------------------------------------------------------------------- Quality reports (Phase 5)
Severity = Literal["critical", "high", "medium", "low", "info"]


class Finding(BaseModel):
    file: str
    line: int | None = None
    severity: Severity = "medium"
    category: str
    message: str
    suggestion: str | None = None
    source: Literal["static", "llm", "runtime", "scanner"] = "static"


class LLMFindings(BaseModel):
    """What the model is asked for; validated against real files before being accepted."""
    findings: list[Finding] = Field(default_factory=list)
    summary: str


class IntegrationReport(BaseModel):
    frontend_calls: list[str]
    backend_routes: list[str]
    mismatches: list[Finding] = Field(default_factory=list)
    runtime: list[dict] = Field(default_factory=list)
    runtime_error: str | None = None
    execution: str = Field(description="How the runtime check ran (sandbox mode) or why it was skipped")
    fixed_files: list[str] = Field(default_factory=list)
    ok: bool


class ReviewReport(BaseModel):
    findings: list[Finding]
    summary: str
    files_reviewed: int
    score: int = Field(ge=0, le=100)


class TestFailure(BaseModel):
    __test__ = False
    test: str
    category: str
    message: str


class TestReport(BaseModel):
    __test__ = False
    run_id: str | None
    total: int
    passed: int
    failed: int
    errors: int
    skipped: int
    failures: list[TestFailure] = Field(default_factory=list)
    generated_test_files: list[str] = Field(default_factory=list)
    coverage_percent: float | None = None
    execution: str
    bugs_identified: int = 0
    bugs_resolved: int = 0
    debug_rounds: int = 0
    unresolved: list[str] = Field(default_factory=list)


class DebugDiagnosis(BaseModel):
    root_cause: str
    category: Literal["critical", "functional", "ui", "integration", "performance", "security"]
    target_file: str = Field(description="The single file to change to fix the failure")
    fix_instructions: str
    test_is_wrong: bool = Field(default=False, description="True only if the application is right and the test is wrong")
    confidence: Literal["low", "medium", "high"] = "medium"


class DebugAttempt(BaseModel):
    signature: str
    test: str
    attempt: int
    root_cause: str
    target_file: str
    outcome: Literal["fixed", "failed", "escalated", "skipped"]
    detail: str = ""


class DebugReport(BaseModel):
    attempts: list[DebugAttempt] = Field(default_factory=list)
    fixed: list[str] = Field(default_factory=list)
    unresolved: list[str] = Field(default_factory=list)


class DependencyScan(BaseModel):
    status: Literal["completed", "partial", "unavailable"]
    checked: list[str] = Field(default_factory=list)
    vulnerable: list[dict] = Field(default_factory=list)
    note: str | None = None


class SecurityReport(BaseModel):
    findings: list[Finding]
    dependency_scan: DependencyScan
    summary: str
    passed: bool


class PerformanceReport(BaseModel):
    findings: list[Finding]
    endpoint_timings: list[dict] = Field(default_factory=list)
    recommendations: list[str] = Field(default_factory=list)
    execution: str


# --------------------------------------------------------------------------- Phase 6
class PackageMapping(BaseModel):
    mappings: dict[str, str] = Field(description="python import name -> PyPI distribution name")


class DependencyReport(BaseModel):
    requirements: list[str]
    dev_requirements: list[str]
    imports: dict[str, str] = Field(description="import name -> distribution")
    missing_from_requirements: list[str] = Field(default_factory=list)
    unused_requirements: list[str] = Field(default_factory=list)
    not_installed: list[str] = Field(default_factory=list, description="required but absent from the execution environment")
    conflicts: list[str] = Field(default_factory=list)
    ok: bool


class MemorySnapshot(BaseModel):
    namespaces: dict[str, int]
    decisions: list[dict] = Field(default_factory=list)
    files: int = 0
    completed_tasks: list[str] = Field(default_factory=list)
    pending_tasks: list[str] = Field(default_factory=list)
    errors: list[dict] = Field(default_factory=list)
    debugging_attempts: int = 0


class SupervisorReport(BaseModel):
    consistent: bool
    checks: list[dict] = Field(default_factory=list)
    escalations: list[dict] = Field(default_factory=list)


# --------------------------------------------------------------------------- Phase 8
class ReadmeContent(BaseModel):
    overview: str = Field(description="2-4 sentence description of what the application does")
    features: list[str] = Field(min_length=1, description="User-facing features that exist in the code")
    usage: list[str] = Field(min_length=1, description="Step-by-step usage instructions for an end user")
    notes: list[str] = Field(default_factory=list, description="Limitations or assumptions worth knowing")


class DocumentationReport(BaseModel):
    files: list[FileArtifact]
    api_source: Literal["openapi", "contract"]
    endpoints_documented: int


class ReadinessCheck(BaseModel):
    name: str
    ok: bool
    detail: str


class DeploymentReport(BaseModel):
    files: list[FileArtifact]
    checks: list[ReadinessCheck]
    ready: bool
    providers: list[dict]
    build_verified: str
