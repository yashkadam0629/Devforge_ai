"""Project lifecycle: creation, isolated workspace directory, initial memory, deletion."""
from __future__ import annotations

import re
import shutil
import unicodedata
from pathlib import Path

from sqlalchemy.orm import Session

from app.config.settings import get_settings
from app.database.models import Project, ProjectStatus
from app.database.repositories import MemoryRepository, ProjectRepository
from app.security.path_validator import resolve_in_workspace
from app.utils.exceptions import SecurityViolation

WORKSPACE_SUBDIRS = ("frontend", "backend", "database", "tests", "documentation", "deployment")


def slugify(value: str, max_len: int = 60) -> str:
    value = unicodedata.normalize("NFKD", value).encode("ascii", "ignore").decode()
    value = re.sub(r"[^a-zA-Z0-9]+", "-", value).strip("-").lower()
    return (value or "project")[:max_len].strip("-")


class ProjectService:
    def __init__(self, db: Session, base_dir: Path | None = None):
        self.db = db
        self.repo = ProjectRepository(db)
        self.base_dir = Path(base_dir or get_settings().generated_projects_dir).resolve()

    def _unique_slug(self, name: str) -> str:
        base = slugify(name)
        slug, n = base, 2
        while self.repo.slug_exists(slug) or (self.base_dir / slug).exists():
            slug, n = f"{base}-{n}", n + 1
        return slug

    def create(self, *, name: str, description: str, llm_provider: str, llm_model: str | None = None,
               requirements: str | None = None, additional_instructions: str | None = None,
               language: str = "python", database_choice: str = "sqlite",
               frontend_choice: str = "html-css-vanilla-js") -> Project:
        slug = self._unique_slug(name)
        workspace = resolve_in_workspace(self.base_dir, slug)
        workspace.mkdir(parents=True, exist_ok=False)
        for sub in WORKSPACE_SUBDIRS:
            (workspace / sub).mkdir()

        project = self.repo.create(
            slug=slug, name=name.strip(), description=description.strip(), requirements=requirements,
            additional_instructions=additional_instructions, language=language, database_choice=database_choice,
            frontend_choice=frontend_choice, llm_provider=llm_provider, llm_model=llm_model,
            status=ProjectStatus.DRAFT, current_stage="created", workspace_path=str(workspace),
        )
        # Persist the original request so every later agent (and restarts) can retrieve it.
        MemoryRepository(self.db).set(project.id, "requirements", "original_request", {
            "name": project.name, "description": project.description, "requirements": requirements,
            "additional_instructions": additional_instructions, "language": language,
            "database": database_choice, "frontend": frontend_choice,
        })
        return project

    def delete(self, project: Project) -> None:
        workspace = Path(project.workspace_path).resolve()
        if self.base_dir not in workspace.parents:
            raise SecurityViolation("Refusing to delete a directory outside generated_projects/")
        self.repo.delete(project)
        self.db.flush()
        shutil.rmtree(workspace, ignore_errors=True)
