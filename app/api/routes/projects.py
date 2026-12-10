"""Project endpoints (Phase 1: CRUD, tasks, logs, files, memory, LLM usage)."""
from __future__ import annotations

from pathlib import Path

from fastapi import APIRouter, Depends, Query, status
from fastapi.responses import Response
from pydantic import BaseModel, Field
from sqlalchemy import Integer, select
from sqlalchemy.orm import Session

from app.api.schemas import (ActivityOut, ApprovalRequest, CheckpointRequest, ModifyRequest, ProjectCreate, ProjectOut,
                             RegenerateRequest, StartRequest, TaskOut)
from app.config.settings import get_settings
from app.database.database import get_db, session_scope
from app.agents.base_agent import OUTPUTS_NS
from app.database.models import AgentExecution, ProjectStatus
from app.database.repositories import (
    ActivityRepository,
    LLMUsageRepository,
    MemoryRepository,
    ProjectRepository,
    TaskRepository,
)
from app.orchestration.agent_registry import AGENT_CATALOG, AGENTS_BY_ID
from app.orchestration.event_manager import event_manager
from app.orchestration.orchestrator import RunOptions, get_orchestrator
from app.orchestration.workflow_manager import NODES_BY_ID, workflow_tasks
from app.services import agent_runner
from app.services.project_service import ProjectService
from app.services.settings_service import SettingsService
from app.utils.exceptions import ConflictError, NotFoundError, ValidationError

router = APIRouter(prefix="/api/projects", tags=["projects"])


@router.post("", response_model=ProjectOut, status_code=status.HTTP_201_CREATED)
async def create_project(body: ProjectCreate, db: Session = Depends(get_db)):
    provider = body.llm_provider or SettingsService.public_view()["default_provider"]
    project = ProjectService(db).create(
        name=body.name, description=body.description, requirements=body.requirements,
        additional_instructions=body.additional_instructions, language=body.language,
        database_choice=body.database_choice, frontend_choice=body.frontend_choice,
        llm_provider=provider, llm_model=body.llm_model,
    )
    db.commit()
    await event_manager.emit("project.created", f"Project '{project.name}' created.", project_id=project.id,
                             data={"slug": project.slug, "provider": provider})
    return project


@router.get("", response_model=list[ProjectOut])
def list_projects(status_filter: ProjectStatus | None = Query(None, alias="status"),
                  limit: int = Query(100, ge=1, le=500), offset: int = Query(0, ge=0),
                  db: Session = Depends(get_db)):
    return ProjectRepository(db).list(status=status_filter, limit=limit, offset=offset)


@router.get("/{project_id}", response_model=ProjectOut)
def get_project(project_id: str, db: Session = Depends(get_db)):
    return ProjectRepository(db).get(project_id)


@router.delete("/{project_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_project(project_id: str, confirm: bool = Query(False), db: Session = Depends(get_db)):
    """Destructive: requires ?confirm=true (human-in-the-loop approval)."""
    project = ProjectRepository(db).get(project_id)
    if not confirm:
        raise ValidationError("Deleting a project removes its files. Repeat with ?confirm=true to approve.")
    if project.status == ProjectStatus.RUNNING or get_orchestrator().is_active(project_id):
        raise ConflictError("Pause the project before deleting it.")
    name = project.name
    ProjectService(db).delete(project)
    db.commit()
    await event_manager.emit("project.deleted", f"Project '{name}' deleted.", data={"project_id": project_id})


@router.get("/{project_id}/tasks", response_model=list[TaskOut])
def project_tasks(project_id: str, kind: str | None = Query(None, pattern="^(plan|workflow)$"),
                  db: Session = Depends(get_db)):
    ProjectRepository(db).get(project_id)
    tasks = TaskRepository(db).list_for_project(project_id)
    return [t for t in tasks if kind is None or t.kind == kind]


@router.post("/{project_id}/start", status_code=status.HTTP_202_ACCEPTED)
async def start_project(project_id: str, body: StartRequest | None = None, db: Session = Depends(get_db)):
    """Start the full multi-agent workflow (runs in the background; follow it over WebSocket)."""
    body = body or StartRequest()
    ProjectRepository(db).get(project_id)
    db.close()
    await get_orchestrator().start(project_id, RunOptions(body.wait_for_clarifications, body.approve_architecture,
                                                          body.max_parallel), restart=body.restart)
    return {"project_id": project_id, "status": "running"}


@router.post("/{project_id}/pause", status_code=status.HTTP_202_ACCEPTED)
async def pause_project(project_id: str, db: Session = Depends(get_db)):
    ProjectRepository(db).get(project_id)
    await get_orchestrator().pause(project_id)
    return {"project_id": project_id, "status": "pausing"}


@router.post("/{project_id}/resume", status_code=status.HTTP_202_ACCEPTED)
async def resume_project(project_id: str, db: Session = Depends(get_db)):
    ProjectRepository(db).get(project_id)
    db.close()
    await get_orchestrator().resume(project_id)
    return {"project_id": project_id, "status": "running"}


@router.get("/{project_id}/workflow")
def project_workflow(project_id: str, db: Session = Depends(get_db)):
    """Workflow DAG with live node states (empty until the workflow is started)."""
    project = ProjectRepository(db).get(project_id)
    tasks = workflow_tasks(db, project_id)
    return {
        "project_id": project_id, "status": project.status.value, "progress": project.progress,
        "current_stage": project.current_stage, "active": get_orchestrator().is_active(project_id),
        "nodes": [{"task_id": t.id, "agent_id": t.agent_id, "name": AGENTS_BY_ID[t.agent_id].name,
                   "status": t.status.value, "depends_on": t.depends_on, "attempts": t.attempts, "error": t.error,
                   "waits_for": list(NODES_BY_ID[t.agent_id].waits_for) if t.agent_id in NODES_BY_ID else [],
                   "result": t.result, "updated_at": t.updated_at} for t in tasks],
    }


@router.post("/{project_id}/approvals/{task_id}")
async def resolve_approval(project_id: str, task_id: str, body: ApprovalRequest, db: Session = Depends(get_db)):
    ProjectRepository(db).get(project_id)
    db.close()
    return await get_orchestrator().approve(project_id, task_id, approved=body.approved, answers=body.answers,
                                            comment=body.comment)


@router.get("/{project_id}/logs", response_model=list[ActivityOut])
def project_logs(project_id: str, limit: int = Query(200, ge=1, le=1000), agent_id: str | None = Query(None),
                 db: Session = Depends(get_db)):
    ProjectRepository(db).get(project_id)
    rows = ActivityRepository(db).recent(project_id=project_id, limit=limit if not agent_id else 1000)
    return [r for r in rows if not agent_id or r.agent_id == agent_id][:limit]


@router.get("/{project_id}/memory/{namespace}")
def project_memory(project_id: str, namespace: str, db: Session = Depends(get_db)):
    ProjectRepository(db).get(project_id)
    return MemoryRepository(db).get_namespace(project_id, namespace)


@router.get("/{project_id}/files")
def project_files(project_id: str, db: Session = Depends(get_db)):
    """Lists what is physically on disk in the project's workspace."""
    project = ProjectRepository(db).get(project_id)
    root = Path(project.workspace_path).resolve()
    base = Path(get_settings().generated_projects_dir).resolve()
    if base not in root.parents or not root.exists():
        return []
    items = []
    for p in sorted(root.rglob("*")):
        rel = p.relative_to(root).as_posix()
        if p.is_symlink() or rel == ".devforge" or rel.startswith(".devforge/") or rel.endswith(".tmp"):
            continue
        items.append({"path": p.relative_to(root).as_posix(), "type": "dir" if p.is_dir() else "file",
                      "size": p.stat().st_size if p.is_file() else None})
    return items


@router.get("/{project_id}/usage")
def project_usage(project_id: str, db: Session = Depends(get_db)):
    ProjectRepository(db).get(project_id)
    return LLMUsageRepository(db).summary(project_id)


@router.get("/{project_id}/agents")
def project_agents(project_id: str, db: Session = Depends(get_db)):
    """Per-agent status for this project, built from real execution records."""
    ProjectRepository(db).get(project_id)
    outputs = MemoryRepository(db).get_namespace(project_id, OUTPUTS_NS)
    executions = db.scalars(select(AgentExecution).where(AgentExecution.project_id == project_id)
                            .order_by(AgentExecution.started_at)).all()
    latest: dict[str, AgentExecution] = {}
    counts: dict[str, int] = {}
    for ex in executions:
        latest[ex.agent_id] = ex
        counts[ex.agent_id] = counts.get(ex.agent_id, 0) + (ex.status.value == "completed")
    running = set(agent_runner.running_agents(project_id))
    result = []
    for spec in AGENT_CATALOG:
        ex = latest.get(spec.id)
        deps = getattr(agent_runner.load_agent(spec.id), "depends_on", ()) if spec.implemented else ()
        result.append({
            "id": spec.id, "name": spec.name, "description": spec.description, "implemented": spec.implemented,
            "status": "running" if spec.id in running else (ex.status.value if ex else "waiting"),
            "has_output": spec.id in outputs, "depends_on": list(deps),
            "ready": spec.implemented and all(d in outputs for d in deps),
            "completed_runs": counts.get(spec.id, 0),
            "last_started_at": ex.started_at if ex else None, "last_duration_ms": ex.duration_ms if ex else None,
            "last_error": ex.error if ex else None,
        })
    return result


@router.post("/{project_id}/agents/{agent_id}/run", status_code=status.HTTP_202_ACCEPTED)
async def run_agent(project_id: str, agent_id: str, db: Session = Depends(get_db)):
    """Start one agent in the background; progress arrives as WebSocket events."""
    ProjectRepository(db).get(project_id)
    if agent_id not in AGENTS_BY_ID:
        raise ValidationError(f"Unknown agent '{agent_id}'")
    agent_runner.start_agent(project_id, agent_id)
    return {"project_id": project_id, "agent_id": agent_id, "status": "started"}


@router.get("/{project_id}/agents/{agent_id}/output")
def agent_output(project_id: str, agent_id: str, db: Session = Depends(get_db)):
    ProjectRepository(db).get(project_id)
    output = MemoryRepository(db).get_namespace(project_id, OUTPUTS_NS).get(agent_id)
    if output is None:
        raise NotFoundError(f"Agent '{agent_id}' has no output for this project yet")
    return output


# ---------------------------------------------------------------- Phase 4: files, versions, changes
def _file_manager(db: Session, project_id: str):
    from app.services.file_manager import FileManager

    p = ProjectRepository(db).get(project_id)
    return p, FileManager(p.id, p.workspace_path)


@router.get("/{project_id}/files/content")
def file_content(project_id: str, path: str = Query(..., max_length=400), db: Session = Depends(get_db)):
    _, fm = _file_manager(db, project_id)
    content = fm.read(path)
    return {"path": path, "content": content, "size": len(content.encode())}


@router.get("/{project_id}/files/history")
def file_history(project_id: str, path: str | None = Query(None, max_length=400), db: Session = Depends(get_db)):
    _, fm = _file_manager(db, project_id)
    return [{"path": h.path, "version": h.version, "agent": h.created_by_agent, "summary": h.change_summary,
             "size": h.size_bytes, "deleted": h.is_deleted, "created_at": h.created_at} for h in fm.history(path)]


@router.get("/{project_id}/download")
def download_project(project_id: str, db: Session = Depends(get_db)):
    p, fm = _file_manager(db, project_id)
    return Response(fm.export_zip(), media_type="application/zip",
                    headers={"Content-Disposition": f'attachment; filename="{p.slug}.zip"'})


@router.get("/{project_id}/versions")
def project_versions(project_id: str, db: Session = Depends(get_db)):
    from app.services.version_service import list_versions

    ProjectRepository(db).get(project_id)
    return list_versions(project_id)


@router.post("/{project_id}/versions", status_code=status.HTTP_201_CREATED)
async def create_version(project_id: str, body: CheckpointRequest, db: Session = Depends(get_db)):
    from app.services.version_service import create_checkpoint

    ProjectRepository(db).get(project_id)
    v = create_checkpoint(project_id, body.label)
    await event_manager.emit("version.created", f"Checkpoint v{v.number}: {v.label}.", project_id=project_id)
    return {"number": v.number, "label": v.label}


@router.get("/{project_id}/versions/{number}/download")
def download_version(project_id: str, number: int, db: Session = Depends(get_db)):
    from app.services.version_service import version_bytes

    p = ProjectRepository(db).get(project_id)
    return Response(version_bytes(project_id, number), media_type="application/zip",
                    headers={"Content-Disposition": f'attachment; filename="{p.slug}-v{number}.zip"'})


@router.post("/{project_id}/versions/{number}/restore")
async def restore_version(project_id: str, number: int, confirm: bool = Query(False), db: Session = Depends(get_db)):
    from app.services.version_service import restore_version as do_restore

    ProjectRepository(db).get(project_id)
    if get_orchestrator().is_active(project_id):
        raise ConflictError("Pause the workflow before restoring a version")
    result = do_restore(project_id, number, approved=confirm)
    await event_manager.emit("version.restored", f"Restored version {number} (current state saved as "
                             f"v{result['safety_checkpoint']}).", level="warning", project_id=project_id)
    return result


@router.post("/{project_id}/modify", status_code=status.HTTP_202_ACCEPTED)
async def modify_project(project_id: str, body: ModifyRequest, db: Session = Depends(get_db)):
    """Natural-language change: plans the change now; applies it in the background unless approval is needed."""
    from app.services.change_service import ChangeService

    ProjectRepository(db).get(project_id)
    db.close()
    if get_orchestrator().is_active(project_id):
        raise ConflictError("Wait for (or pause) the running workflow before requesting a change")
    svc = ChangeService(project_id)
    record = await svc.plan(body.request)
    if body.auto_apply and record["status"] == "planned":
        svc.start_apply(record["id"], approved=False)
        record["status"] = "applying"
    return record


@router.get("/{project_id}/changes")
def list_changes(project_id: str, db: Session = Depends(get_db)):
    from app.services.change_service import ChangeService

    ProjectRepository(db).get(project_id)
    return ChangeService(project_id).list()


@router.post("/{project_id}/changes/{change_id}/apply", status_code=status.HTTP_202_ACCEPTED)
async def apply_change(project_id: str, change_id: str, approve: bool = Query(False), db: Session = Depends(get_db)):
    from app.services.change_service import ChangeService

    ProjectRepository(db).get(project_id)
    svc = ChangeService(project_id)
    rec = svc.get(change_id)
    if rec["status"] == "awaiting_approval" and not approve:
        raise ValidationError("This change needs approval; repeat with ?approve=true")
    svc.start_apply(change_id, approved=approve)
    return {"id": change_id, "status": "applying"}


@router.post("/{project_id}/files/regenerate")
async def regenerate_file(project_id: str, body: RegenerateRequest, db: Session = Depends(get_db)):
    """Targeted regeneration of a single existing file by its owning developer agent."""
    from app.services.change_service import ChangeService

    _, fm = _file_manager(db, project_id)
    db.close()
    if not fm.exists(body.path):
        raise NotFoundError(f"File {body.path!r} not found")
    if not body.path.startswith(("frontend/", "backend/app/")) or body.path in ("backend/app/models.py", "backend/app/database.py"):
        raise ValidationError("Only frontend/ and backend/app/ source files can be regenerated (models come from the schema)")
    from app.agents.contracts import ChangePlan, FileChange

    svc = ChangeService(project_id)
    owner = "frontend" if body.path.startswith("frontend/") else "backend"
    plan = ChangePlan(summary=f"Regenerate {body.path}", reasoning="User request",
                      file_changes=[FileChange(path=body.path, action="modify", owner=owner, instructions=body.instructions)])
    import uuid
    from datetime import datetime, timezone
    change_id = uuid.uuid4().hex[:12]
    svc._save(change_id, {"id": change_id, "request": f"Regenerate {body.path}: {body.instructions}",
                          "plan": plan.model_dump(mode="json"), "status": "planned",
                          "created_at": datetime.now(timezone.utc).isoformat(), "result": None})
    return await svc.apply(change_id, run_quality=False)


@router.get("/{project_id}/memory")
def project_memory_all(project_id: str, db: Session = Depends(get_db)):
    """Everything the project remembers, grouped by namespace (persistent across restarts)."""
    from app.database.models import ProjectMemory

    ProjectRepository(db).get(project_id)
    rows = db.query(ProjectMemory).filter(ProjectMemory.project_id == project_id).all()
    out: dict[str, dict] = {}
    for r in rows:
        if r.namespace != OUTPUTS_NS:
            out.setdefault(r.namespace, {})[r.key] = r.value
    out["agent_outputs"] = sorted(MemoryRepository(db).get_namespace(project_id, OUTPUTS_NS))
    return out


@router.get("/{project_id}/sandbox")
def sandbox_status(project_id: str, db: Session = Depends(get_db)):
    from app.security import sandbox
    from app.services import execution_service

    ProjectRepository(db).get(project_id)
    info = sandbox.describe()
    info.update(host_approved=execution_service.host_approved(project_id),
                host_declined=execution_service.host_declined(project_id))
    return info


@router.post("/{project_id}/sandbox/approve-host")
async def approve_host_execution(project_id: str, approve: bool = Query(...), db: Session = Depends(get_db)):
    from app.services import execution_service

    ProjectRepository(db).get(project_id)
    execution_service.set_host_approval(project_id, approve)
    await event_manager.emit("sandbox.approval", f"Host execution {'approved' if approve else 'declined'} for this project.",
                             project_id=project_id)
    return {"host_approved": approve}


# ---------------------------------------------------------------- Phase 7: monitoring data
@router.get("/{project_id}/agents/{agent_id}/executions")
def agent_executions(project_id: str, agent_id: str, db: Session = Depends(get_db)):
    ProjectRepository(db).get(project_id)
    rows = db.scalars(select(AgentExecution).where(AgentExecution.project_id == project_id,
                                                   AgentExecution.agent_id == agent_id)
                      .order_by(AgentExecution.started_at.desc()).limit(50)).all()
    return [{"id": e.id, "status": e.status.value, "started_at": e.started_at, "finished_at": e.finished_at,
             "duration_ms": e.duration_ms, "error": e.error} for e in rows]


@router.get("/{project_id}/tests")
def project_tests(project_id: str, db: Session = Depends(get_db)):
    """Latest test report (from the Testing agent) + per-run history from recorded results."""
    from sqlalchemy import func

    from app.database.models import TestResult

    ProjectRepository(db).get(project_id)
    report = MemoryRepository(db).get_namespace(project_id, OUTPUTS_NS).get("testing")
    runs = db.execute(select(TestResult.run_id, func.min(TestResult.created_at), TestResult.outcome, func.count())
                      .where(TestResult.project_id == project_id)
                      .group_by(TestResult.run_id, TestResult.outcome)).all()
    history: dict[str, dict] = {}
    for run_id, created, outcome, count in runs:
        h = history.setdefault(run_id, {"run_id": run_id, "created_at": created, "passed": 0, "failed": 0, "error": 0,
                                        "skipped": 0})
        h[outcome] = count
        h["created_at"] = min(h["created_at"], created)
    latest_id = report.get("run_id") if report else None
    results = []
    if latest_id:
        results = [{"test": r.test_name, "outcome": r.outcome, "duration_ms": r.duration_ms,
                    "category": r.category.value if r.category else None, "message": r.message}
                   for r in db.scalars(select(TestResult).where(TestResult.run_id == latest_id))]
    security = MemoryRepository(db).get_namespace(project_id, OUTPUTS_NS).get("security")
    return {"report": report, "results": results,
            "history": sorted(history.values(), key=lambda h: h["created_at"], reverse=True),
            "security": security}


@router.get("/{project_id}/debug-history")
def debug_history(project_id: str, db: Session = Depends(get_db)):
    from app.database.models import DebugHistory

    ProjectRepository(db).get(project_id)
    rows = db.scalars(select(DebugHistory).where(DebugHistory.project_id == project_id)
                      .order_by(DebugHistory.created_at.desc()).limit(200)).all()
    return [{"attempt": r.attempt, "signature": r.error_signature, "root_cause": r.root_cause, "file": r.patch,
             "outcome": r.outcome, "created_at": r.created_at} for r in rows]


@router.get("/{project_id}/usage/agents")
def usage_by_agent(project_id: str, db: Session = Depends(get_db)):
    """Real token usage per agent (from provider responses); cost only where pricing is configured."""
    from sqlalchemy import func

    from app.database.models import LLMUsage

    ProjectRepository(db).get(project_id)
    rows = db.execute(select(LLMUsage.agent_id, LLMUsage.provider, LLMUsage.model, func.count(),
                             func.coalesce(func.sum(LLMUsage.input_tokens), 0),
                             func.coalesce(func.sum(LLMUsage.output_tokens), 0), func.sum(LLMUsage.estimated_cost_usd),
                             func.sum(func.cast(LLMUsage.success == False, Integer)))  # noqa: E712
                      .where(LLMUsage.project_id == project_id)
                      .group_by(LLMUsage.agent_id, LLMUsage.provider, LLMUsage.model)).all()
    return [{"agent_id": a, "provider": p, "model": m, "calls": c, "input_tokens": int(i), "output_tokens": int(o),
             "estimated_cost_usd": round(cost, 6) if cost is not None else None, "failed_calls": int(f or 0)}
            for a, p, m, c, i, o, cost, f in rows]


@router.post("/{project_id}/tests/run", status_code=status.HTTP_202_ACCEPTED)
async def rerun_tests(project_id: str, db: Session = Depends(get_db)):
    """Re-run the testing node (self-healing loop included) and everything downstream of it."""
    ProjectRepository(db).get(project_id)
    db.close()
    nodes = await get_orchestrator().rerun_nodes(project_id, ["testing"])
    return {"rerunning": nodes}


# ---------------------------------------------------------------- Phase 8: deployment
class DeployRequest(BaseModel):
    provider: str = Field(default="docker-local", pattern="^(docker-local|fly|render)$")


@router.get("/{project_id}/deployment")
def deployment_overview(project_id: str, db: Session = Depends(get_db)):
    from app.services import deployment_service as ds

    ProjectRepository(db).get(project_id)
    return {"report": ds.readiness(project_id), "providers": ds.provider_status(), "history": ds.history(project_id)}


@router.post("/{project_id}/deploy", status_code=status.HTTP_201_CREATED)
async def request_deployment(project_id: str, body: DeployRequest, db: Session = Depends(get_db)):
    """Step 1: check readiness and record the deployment plan. Nothing is deployed until it is approved."""
    from app.services import deployment_service as ds

    ProjectRepository(db).get(project_id)
    result = ds.request(project_id, body.provider)
    await event_manager.emit("deployment.requested", f"Deployment to {body.provider} planned — waiting for your "
                             "confirmation.", project_id=project_id, agent_id="deployment", data=result)
    return result


@router.post("/{project_id}/deployments/{deployment_id}/approve", status_code=status.HTTP_202_ACCEPTED)
async def approve_deployment(project_id: str, deployment_id: str, confirm: bool = Query(False),
                             db: Session = Depends(get_db)):
    """Step 2: explicit confirmation. Runs the planned commands in the background."""
    import asyncio

    from app.services import deployment_service as ds

    ProjectRepository(db).get(project_id)
    if not confirm:
        raise ValidationError("Deployment requires explicit confirmation: repeat with ?confirm=true")

    async def run():
        try:
            r = await ds.approve(project_id, deployment_id, confirm=True)
            await event_manager.emit("deployment.finished", f"Deployment {r['status']}.", project_id=project_id,
                                     agent_id="deployment", level="info" if r["status"] in ("deployed", "manual_steps") else "error",
                                     data=r)
        except Exception as exc:
            await event_manager.emit("deployment.finished", f"Deployment failed: {getattr(exc, 'message', exc)}",
                                     project_id=project_id, agent_id="deployment", level="error")

    with session_scope() as s:  # validate state synchronously so the caller gets a clear error
        from app.database.models import DeploymentHistory
        d = s.get(DeploymentHistory, deployment_id)
        if d is None or d.project_id != project_id:
            raise NotFoundError("Deployment not found")
        if d.status != "awaiting_approval":
            raise ConflictError(f"Deployment is {d.status}, not awaiting approval")
    asyncio.create_task(run())
    await event_manager.emit("deployment.approved", "Deployment approved — starting.", project_id=project_id,
                             agent_id="deployment")
    return {"id": deployment_id, "status": "deploying"}


@router.post("/{project_id}/deployments/{deployment_id}/reject")
async def reject_deployment(project_id: str, deployment_id: str, db: Session = Depends(get_db)):
    from app.services import deployment_service as ds

    ProjectRepository(db).get(project_id)
    ds.reject(project_id, deployment_id)
    await event_manager.emit("deployment.rejected", "Deployment cancelled.", project_id=project_id, agent_id="deployment")
    return {"id": deployment_id, "status": "rejected"}
