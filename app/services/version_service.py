"""Project versions: zip snapshots of the workspace stored in .devforge/versions/.

Checkpoints are created automatically at important stages (via an orchestrator hook),
before every change request is applied, and on demand. Restoring a version first
checkpoints the current state, so a restore can always be undone.
"""
from __future__ import annotations

import io
import zipfile
from pathlib import Path

from sqlalchemy import func, select

from app.database.database import session_scope
from app.database.models import Project, ProjectVersion
from app.services.file_manager import INTERNAL_DIR, FileManager
from app.utils.exceptions import NotFoundError, ValidationError


def _fm(project_id: str) -> FileManager:
    with session_scope() as db:
        p = db.get(Project, project_id)
        if p is None:
            raise NotFoundError(f"Project '{project_id}' not found")
        return FileManager(p.id, p.workspace_path)


def create_checkpoint(project_id: str, label: str) -> ProjectVersion:
    fm = _fm(project_id)
    data = fm.export_zip()
    with session_scope() as db:
        number = (db.scalar(select(func.max(ProjectVersion.number)).where(ProjectVersion.project_id == project_id)) or 0) + 1
        rel = f"{INTERNAL_DIR}/versions/v{number}.zip"
        target = fm.root / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
        v = ProjectVersion(project_id=project_id, number=number, label=label[:200], snapshot_path=rel)
        db.add(v)
        db.flush()
        return v


def list_versions(project_id: str) -> list[dict]:
    with session_scope() as db:
        rows = db.scalars(select(ProjectVersion).where(ProjectVersion.project_id == project_id)
                          .order_by(ProjectVersion.number)).all()
        out = []
        for v in rows:
            with zipfile.ZipFile(_fm(project_id).root / v.snapshot_path) as zf:
                files = len(zf.namelist())
            out.append({"number": v.number, "label": v.label, "created_at": v.created_at, "files": files})
        return out


def version_bytes(project_id: str, number: int) -> bytes:
    fm = _fm(project_id)
    with session_scope() as db:
        v = db.scalar(select(ProjectVersion).where(ProjectVersion.project_id == project_id,
                                                   ProjectVersion.number == number))
        if v is None:
            raise NotFoundError(f"Version {number} not found")
        return (fm.root / v.snapshot_path).read_bytes()


def restore_version(project_id: str, number: int, *, approved: bool) -> dict:
    """Destructive: replaces the workspace contents. Requires approval; current state is checkpointed first."""
    if not approved:
        raise ValidationError("Restoring a version replaces the current files. Repeat with confirm=true to approve.")
    data = version_bytes(project_id, number)
    safety = create_checkpoint(project_id, f"Before restoring version {number}")
    fm = _fm(project_id)
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        snapshot = {n: zf.read(n).decode("utf-8") for n in zf.namelist() if not n.endswith("/")}
    current = set(fm.list_files())
    for rel in sorted(current - set(snapshot)):
        fm.delete(rel, approved=True, agent_id="version_restore")
    for rel, content in snapshot.items():
        fm.write(rel, content, agent_id="version_restore", overwrite=True, summary=f"Restored from version {number}")
    return {"restored": number, "files": len(snapshot), "safety_checkpoint": safety.number}


class CheckpointHook:
    """Orchestrator hook: checkpoints after the stages that change the codebase meaningfully."""

    LABELS = {
        "architecture": "Initial architecture",
        "database": "Database designed",
        "frontend": "Frontend generated",
        "backend": "Backend generated",
        "integration": "Frontend and backend integrated",
        "testing": "Testing completed",
        "deployment": "Deployment configuration prepared",
    }

    async def before_node(self, orch, ctx, node) -> None:
        return None

    async def after_node(self, orch, ctx, node, output) -> None:
        label = self.LABELS.get(node.agent_id)
        if label:
            v = create_checkpoint(ctx.project_id, label)
            await ctx.events.emit("version.created", f"Checkpoint v{v.number}: {label}.", project_id=ctx.project_id,
                                  agent_id=node.agent_id, data={"version": v.number})

    async def on_failure(self, orch, ctx, node, exc, attempt) -> bool:
        return True

    async def on_workflow_end(self, orch, project_id: str, ok: bool) -> None:
        if ok:
            create_checkpoint(project_id, "Final application")


def workspace_root(project_id: str) -> Path:
    return _fm(project_id).root
