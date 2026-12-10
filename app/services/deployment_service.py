"""Deployment execution — only ever after explicit user approval.

request() checks readiness and records a deployment in `awaiting_approval` with the exact
commands that will run. approve(confirm=True) executes them (argument lists, never a shell)
in a copy of the project, streaming results into the deployment log. Providers:
- docker-local: docker build + run on this machine (needs a Docker daemon)
- fly: flyctl deploy (needs flyctl and FLY_API_TOKEN in the environment)
- render: no API push; Render deploys from a Git repository using deployment/render.yaml, so the
  deployment is recorded as "manual steps" with instructions
Missing tools or credentials are reported as such; nothing is pretended.
"""
from __future__ import annotations

import asyncio
import os
import secrets
import shutil
import subprocess

from app.database.database import session_scope
from app.database.models import DeploymentHistory, Project
from app.database.repositories import MemoryRepository
from app.security import sandbox
from app.utils.exceptions import ConflictError, NotFoundError, ValidationError

PROVIDERS = {
    "docker-local": "Build and run a container on this machine",
    "fly": "Deploy to Fly.io with flyctl",
    "render": "Render Blueprint (deploys from your Git repository)",
}


def provider_status() -> list[dict]:
    fly_ok = bool(shutil.which("flyctl")) and bool(os.environ.get("FLY_API_TOKEN"))
    return [
        {"id": "docker-local", "label": PROVIDERS["docker-local"], "available": sandbox.docker_available(),
         "requirement": "Docker daemon running"},
        {"id": "fly", "label": PROVIDERS["fly"], "available": fly_ok,
         "requirement": "flyctl installed and FLY_API_TOKEN set"},
        {"id": "render", "label": PROVIDERS["render"], "available": True,
         "requirement": "Manual: connect your Git repository in Render"},
    ]


def _plan(provider: str, slug: str) -> list[list[str]]:
    name = f"devforge-{slug}"[:50]
    if provider == "docker-local":
        return [["docker", "build", "-t", f"{name}:latest", "."], ["docker", "rm", "-f", name],
                ["docker", "run", "-d", "--name", name, "-p", "8000:8000", "-e", "SECRET_KEY=<generated>", f"{name}:latest"]]
    if provider == "fly":
        return [["flyctl", "deploy", "--config", "deployment/fly.toml", "--remote-only"]]
    return []


def _project(project_id: str) -> Project:
    with session_scope() as db:
        p = db.get(Project, project_id)
        if p is None:
            raise NotFoundError("Project not found")
        return p


def readiness(project_id: str) -> dict | None:
    with session_scope() as db:
        return MemoryRepository(db).get_namespace(project_id, "agent_outputs").get("deployment")


def request(project_id: str, provider: str) -> dict:
    if provider not in PROVIDERS:
        raise ValidationError(f"Unknown provider {provider!r}; choose one of {sorted(PROVIDERS)}")
    report = readiness(project_id)
    if not report:
        raise ConflictError("Run the workflow first: the Deployment agent has not prepared this project yet")
    failing = [c for c in report["checks"] if not c["ok"]]
    if failing:
        raise ConflictError("Not ready to deploy: " + "; ".join(f"{c['name']}: {c['detail']}" for c in failing),
                            details={"failing": failing})
    p = _project(project_id)
    plan = _plan(provider, p.slug)
    status = next(s for s in provider_status() if s["id"] == provider)
    warning = None if status["available"] else f"{status['label']} is not available here ({status['requirement']})."
    with session_scope() as db:
        d = DeploymentHistory(project_id=project_id, provider=provider, status="awaiting_approval", approved=False,
                              logs="Planned commands:\n" + "\n".join(" ".join(c) for c in plan) if plan else
                              "Render deploys from a Git repository using deployment/render.yaml.")
        db.add(d)
        db.flush()
        return {"id": d.id, "provider": provider, "status": d.status, "plan": [" ".join(c) for c in plan],
                "warning": warning}


def history(project_id: str) -> list[dict]:
    with session_scope() as db:
        rows = db.query(DeploymentHistory).filter(DeploymentHistory.project_id == project_id) \
            .order_by(DeploymentHistory.created_at.desc()).all()
        return [{"id": r.id, "provider": r.provider, "status": r.status, "approved": r.approved, "logs": r.logs,
                 "created_at": r.created_at} for r in rows]


def _update(deployment_id: str, **fields) -> None:
    with session_scope() as db:
        d = db.get(DeploymentHistory, deployment_id)
        for k, v in fields.items():
            setattr(d, k, v)


def reject(project_id: str, deployment_id: str) -> None:
    with session_scope() as db:
        d = db.get(DeploymentHistory, deployment_id)
        if d is None or d.project_id != project_id:
            raise NotFoundError("Deployment not found")
        if d.status != "awaiting_approval":
            raise ConflictError(f"Deployment is {d.status}")
        d.status = "rejected"


async def approve(project_id: str, deployment_id: str, *, confirm: bool, events=None) -> dict:
    if not confirm:
        raise ValidationError("Deployment requires explicit confirmation (confirm=true)")
    with session_scope() as db:
        d = db.get(DeploymentHistory, deployment_id)
        if d is None or d.project_id != project_id:
            raise NotFoundError("Deployment not found")
        if d.status != "awaiting_approval":
            raise ConflictError(f"Deployment is {d.status}, not awaiting approval")
        d.status, d.approved = "deploying", True
        provider = d.provider
    p = _project(project_id)
    log = [f"Approved by user. Provider: {provider}"]
    if provider == "render":
        log.append("Render has no direct upload: push the project to Git and create a Blueprint from deployment/render.yaml.")
        _update(deployment_id, status="manual_steps", logs="\n".join(log))
        return {"id": deployment_id, "status": "manual_steps"}
    status = next(s for s in provider_status() if s["id"] == provider)
    if not status["available"]:
        log.append(f"Cannot deploy: {status['requirement']}.")
        _update(deployment_id, status="failed", logs="\n".join(log))
        return {"id": deployment_id, "status": "failed", "reason": status["requirement"]}

    copy = sandbox.prepare_copy(p.workspace_path)
    try:
        commands = _plan(provider, p.slug)
        if provider == "docker-local":
            commands[2] = [a.replace("<generated>", secrets.token_urlsafe(32)) for a in commands[2]]
        env = {k: v for k, v in os.environ.items() if k in ("PATH", "HOME", "FLY_API_TOKEN", "DOCKER_HOST")}
        ok = True
        for cmd in commands:
            shown = " ".join("SECRET_KEY=***" if a.startswith("SECRET_KEY=") else a for a in cmd)
            log.append(f"$ {shown}")
            proc = await asyncio.to_thread(subprocess.run, cmd, cwd=copy, env=env, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=1800)
            log.append((proc.stdout + proc.stderr)[-4000:].strip())
            if proc.returncode != 0 and cmd[:3] != ["docker", "rm", "-f"]:
                ok = False
                log.append(f"Command failed with exit code {proc.returncode}")
                break
        final = "deployed" if ok else "failed"
        if ok and provider == "docker-local":
            log.append("Running at http://localhost:8000")
        _update(deployment_id, status=final, logs="\n".join(log))
        return {"id": deployment_id, "status": final}
    finally:
        shutil.rmtree(copy, ignore_errors=True)
