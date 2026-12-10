"""Project file manager: the only component that writes inside a project workspace.

- Every path is validated by `security.path_validator` (no traversal / symlink escape).
- Writes are versioned in `generated_files`; overwriting requires `overwrite=True` and
  the previous content is backed up to `.devforge/backups/<path>.v<N>`.
- Deletion requires explicit approval.
"""
from __future__ import annotations

import hashlib
import io
import zipfile
from dataclasses import dataclass
from pathlib import Path

from sqlalchemy import func, select

from app.database.database import session_scope
from app.database.models import GeneratedFile
from app.security.path_validator import resolve_in_workspace, validate_relative_path
from app.utils.exceptions import ConflictError, NotFoundError, SecurityViolation, ValidationError

INTERNAL_DIR = ".devforge"
MAX_FILE_BYTES = 1_000_000


class FileLocks:
    """Path-prefix ownership while agents run concurrently (managed by the Supervisor agent).

    A write is refused when another *active* agent holds a lock covering the path, which prevents
    two agents from silently overwriting each other's files.
    """

    def __init__(self):
        self._locks: dict[str, dict[str, set[str]]] = {}  # project -> agent -> prefixes

    def acquire(self, project_id: str, agent_id: str, prefixes: list[str]) -> list[str]:
        held = self._locks.setdefault(project_id, {})
        clashes = [f"{p} (held by {other})" for other, prefs in held.items() if other != agent_id
                   for p in prefixes for q in prefs if p.startswith(q) or q.startswith(p)]
        if not clashes:
            held[agent_id] = set(prefixes)
        return clashes

    def release(self, project_id: str, agent_id: str) -> None:
        self._locks.get(project_id, {}).pop(agent_id, None)

    def holder(self, project_id: str, path: str, agent_id: str | None) -> str | None:
        for other, prefs in self._locks.get(project_id, {}).items():
            if other != agent_id and any(path.startswith(q) for q in prefs):
                return other
        return None


file_locks = FileLocks()


@dataclass
class WriteResult:
    path: str
    version: int
    size_bytes: int
    sha256: str
    created: bool
    unchanged: bool = False


class FileManager:
    def __init__(self, project_id: str, workspace: str | Path):
        self.project_id = project_id
        self.root = Path(workspace).resolve()
        if not self.root.is_dir():
            raise NotFoundError(f"Workspace {self.root} does not exist")

    # ------------------------------------------------------------------ helpers
    def _abs(self, rel: str) -> Path:
        if str(validate_relative_path(rel)).split("/")[0] == INTERNAL_DIR:
            raise SecurityViolation("The .devforge folder is reserved")
        return resolve_in_workspace(self.root, rel)

    @staticmethod
    def _norm(rel: str) -> str:
        return str(validate_relative_path(rel))

    def _latest_version(self, db, rel: str) -> int:
        return db.scalar(select(func.max(GeneratedFile.version)).where(
            GeneratedFile.project_id == self.project_id, GeneratedFile.path == rel)) or 0

    # ------------------------------------------------------------------ API
    def exists(self, rel: str) -> bool:
        return self._abs(rel).is_file()

    def read(self, rel: str) -> str:
        p = self._abs(rel)
        if not p.is_file():
            raise NotFoundError(f"File {rel!r} not found")
        return p.read_text(encoding="utf-8")

    def create_directory(self, rel: str) -> None:
        self._abs(rel).mkdir(parents=True, exist_ok=True)

    def write(self, rel: str, content: str, *, agent_id: str | None = None, summary: str | None = None,
              overwrite: bool = False) -> WriteResult:
        rel = self._norm(rel)
        owner = file_locks.holder(self.project_id, rel, agent_id)
        if owner:
            raise ConflictError(f"{rel} is locked by the running {owner} agent; refusing a conflicting write")
        data = content.encode("utf-8")
        if len(data) > MAX_FILE_BYTES:
            raise ValidationError(f"{rel} exceeds the {MAX_FILE_BYTES} byte limit")
        target = self._abs(rel)
        digest = hashlib.sha256(data).hexdigest()

        with session_scope() as db:
            latest = self._latest_version(db, rel)
            if target.exists():
                if not overwrite:
                    raise ConflictError(f"{rel} already exists; pass overwrite=True to replace it")
                old = target.read_bytes()
                if hashlib.sha256(old).hexdigest() == digest:
                    return WriteResult(rel, max(latest, 1), len(data), digest, created=False, unchanged=True)
                backup = resolve_in_workspace(self.root, f"{INTERNAL_DIR}/backups/{rel}.v{max(latest, 1)}")
                backup.parent.mkdir(parents=True, exist_ok=True)
                backup.write_bytes(old)
            created = not target.exists()
            target.parent.mkdir(parents=True, exist_ok=True)
            tmp = target.with_name(target.name + ".tmp")
            tmp.write_bytes(data)
            tmp.replace(target)  # atomic on the same filesystem
            version = latest + 1
            db.add(GeneratedFile(project_id=self.project_id, path=rel, version=version, sha256=digest,
                                 size_bytes=len(data), created_by_agent=agent_id, change_summary=summary))
        return WriteResult(rel, version, len(data), digest, created=created)

    def delete(self, rel: str, *, approved: bool = False, agent_id: str | None = None) -> None:
        if not approved:
            raise ValidationError(f"Deleting {rel} requires explicit approval")
        rel = self._norm(rel)
        target = self._abs(rel)
        if not target.is_file():
            raise NotFoundError(f"File {rel!r} not found")
        with session_scope() as db:
            latest = self._latest_version(db, rel)
            backup = resolve_in_workspace(self.root, f"{INTERNAL_DIR}/backups/{rel}.v{max(latest, 1)}.deleted")
            backup.parent.mkdir(parents=True, exist_ok=True)
            backup.write_bytes(target.read_bytes())
            target.unlink()
            db.add(GeneratedFile(project_id=self.project_id, path=rel, version=latest + 1, sha256="",
                                 size_bytes=0, created_by_agent=agent_id, change_summary="deleted",
                                 is_deleted=True))

    def list_files(self) -> list[str]:
        out = []
        for p in sorted(self.root.rglob("*")):
            if p.is_file() and not p.is_symlink():
                rel = p.relative_to(self.root).as_posix()
                if not rel.startswith(INTERNAL_DIR + "/") and not rel.endswith(".tmp"):
                    out.append(rel)
        return out

    def history(self, rel: str | None = None) -> list[GeneratedFile]:
        with session_scope() as db:
            stmt = select(GeneratedFile).where(GeneratedFile.project_id == self.project_id)
            if rel:
                stmt = stmt.where(GeneratedFile.path == self._norm(rel))
            return list(db.scalars(stmt.order_by(GeneratedFile.created_at, GeneratedFile.version)).all())

    def export_zip(self) -> bytes:
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
            for rel in self.list_files():
                zf.write(self.root / rel, arcname=rel)
        return buf.getvalue()
