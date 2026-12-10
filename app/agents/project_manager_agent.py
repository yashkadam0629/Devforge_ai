"""Project Manager Agent.

Turns the user's idea into structured requirements (functional / non-functional),
identifies missing information as clarification questions with default assumptions,
breaks the work into tasks assigned to real DevForge agents with dependencies, groups
them into milestones, and persists the tasks so progress can be tracked.
"""
from __future__ import annotations

from pydantic import BaseModel
from sqlalchemy import delete

from app.agents.base_agent import AgentContext, BaseAgent
from app.agents.contracts import RequirementsSpec
from app.database.database import session_scope
from app.database.models import Task, TaskStatus
from app.orchestration.agent_registry import AGENT_CATALOG, AGENTS_BY_ID

SYSTEM_PROMPT = """You are the Project Manager agent of DevForge AI, an autonomous multi-agent software
development platform. You turn a user's application idea into precise, testable requirements and an
executable plan for specialised agents. Be concrete: every functional requirement must describe
observable behaviour. Never invent business facts the user did not give; when something important is
missing, add a clarification question AND a sensible default assumption so work can continue.
The generated application uses Python (FastAPI) for the backend and plain HTML, CSS and vanilla
JavaScript for the frontend unless the user explicitly asks for something else."""

PROMPT = """Analyse this application request and produce the project plan.

{request}

Available agents (use ONLY these ids for task.agent_id):
{agents}

Rules:
- Functional requirement ids FR-1, FR-2…; non-functional NFR-1…
- Tasks: ids T1, T2…; each task is assigned to exactly one agent; depends_on lists task ids that
  must finish first; there must be no dependency cycles.
- Respect the natural order: requirements → research → architecture → ui/ux & database → frontend
  & backend → integration → review/testing → security/performance → documentation → deployment.
- Use between 8 and 30 tasks. Priority 1 is most urgent.
- Milestones group task ids into deliverable stages.
- Put open questions in missing_information (max 6), each with a default_assumption."""

ALLOWED_AGENTS = {a.id for a in AGENT_CATALOG}


def find_cycle(tasks: dict[str, list[str]]) -> list[str] | None:
    WHITE, GREY, BLACK = 0, 1, 2
    colour = {t: WHITE for t in tasks}
    stack: list[str] = []

    def visit(node: str) -> list[str] | None:
        colour[node] = GREY
        stack.append(node)
        for dep in tasks.get(node, []):
            if dep not in colour:
                continue
            if colour[dep] == GREY:
                return stack[stack.index(dep):] + [dep]
            if colour[dep] == WHITE and (cycle := visit(dep)):
                return cycle
        stack.pop()
        colour[node] = BLACK
        return None

    for t in tasks:
        if colour[t] == WHITE and (cycle := visit(t)):
            return cycle
    return None


def check_requirements(spec: RequirementsSpec) -> list[str]:
    issues: list[str] = []
    req_ids = [r.id for r in spec.functional_requirements + spec.non_functional_requirements]
    dup = {i for i in req_ids if req_ids.count(i) > 1}
    if dup:
        issues.append(f"Duplicate requirement ids: {sorted(dup)}")

    ids = [t.id for t in spec.tasks]
    dup_t = {i for i in ids if ids.count(i) > 1}
    if dup_t:
        issues.append(f"Duplicate task ids: {sorted(dup_t)}")
    id_set = set(ids)
    for t in spec.tasks:
        if t.agent_id not in ALLOWED_AGENTS:
            issues.append(f"Task {t.id} uses unknown agent_id {t.agent_id!r}; allowed: {sorted(ALLOWED_AGENTS)}")
        unknown = [d for d in t.depends_on if d not in id_set]
        if unknown:
            issues.append(f"Task {t.id} depends on unknown task ids {unknown}")
        if t.id in t.depends_on:
            issues.append(f"Task {t.id} depends on itself")
    cycle = find_cycle({t.id: t.depends_on for t in spec.tasks})
    if cycle:
        issues.append(f"Dependency cycle: {' -> '.join(cycle)}")
    for m in spec.milestones:
        bad = [t for t in m.task_ids if t not in id_set]
        if bad:
            issues.append(f"Milestone {m.id} references unknown tasks {bad}")
    return issues


class ProjectManagerAgent(BaseAgent[RequirementsSpec]):
    agent_id = "project_manager"
    name = "Project Manager"
    description = AGENTS_BY_ID["project_manager"].description
    output_model = RequirementsSpec
    system_prompt = SYSTEM_PROMPT

    async def execute(self, ctx: AgentContext, deps: dict[str, BaseModel]) -> RequirementsSpec:
        agents = "\n".join(f"- {a.id}: {a.description}" for a in AGENT_CATALOG)
        spec = await self.ask_structured(ctx, PROMPT.format(request=ctx.request_text(), agents=agents),
                                         RequirementsSpec, check=check_requirements, max_tokens=8000)
        self._persist_tasks(ctx, spec)
        ctx.remember("requirements", "clarifications", [q.model_dump() for q in spec.missing_information])
        ctx.remember("requirements", "assumptions", spec.assumptions)
        return spec

    @staticmethod
    def _persist_tasks(ctx: AgentContext, spec: RequirementsSpec) -> None:
        """Replace the project's not-yet-started tasks with the new plan (re-planning is idempotent)."""
        with session_scope() as db:
            db.execute(delete(Task).where(Task.project_id == ctx.project_id, Task.kind == "plan",
                                          Task.status == TaskStatus.PENDING))
            rows: dict[str, Task] = {}
            for t in spec.tasks:
                row = Task(project_id=ctx.project_id, agent_id=t.agent_id, kind="plan", title=t.title[:255],
                           description=t.description, priority=t.priority, status=TaskStatus.PENDING,
                           result={"plan_id": t.id, "complexity": t.complexity})
                db.add(row)
                db.flush()
                rows[t.id] = row
            for t in spec.tasks:
                rows[t.id].depends_on = [rows[d].id for d in t.depends_on if d in rows]

    def summarize(self, result: RequirementsSpec) -> str:
        return (f"Project analysis completed: {len(result.functional_requirements)} functional and "
                f"{len(result.non_functional_requirements)} non-functional requirements, {len(result.tasks)} tasks, "
                f"{len(result.missing_information)} open question(s).")
