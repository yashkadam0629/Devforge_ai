"""Data-access layer. Routes and services use these instead of raw queries."""
from __future__ import annotations

from collections.abc import Sequence

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.database.models import (
    ActivityLog,
    Agent,
    AppSetting,
    LLMUsage,
    Project,
    ProjectMemory,
    ProjectStatus,
    Task,
)
from app.utils.exceptions import NotFoundError


class ProjectRepository:
    def __init__(self, db: Session):
        self.db = db

    def create(self, **fields) -> Project:
        project = Project(**fields)
        self.db.add(project)
        self.db.flush()
        return project

    def get(self, project_id: str) -> Project:
        project = self.db.get(Project, project_id)
        if project is None:
            raise NotFoundError(f"Project '{project_id}' not found")
        return project

    def list(self, *, status: ProjectStatus | None = None, limit: int = 100, offset: int = 0) -> Sequence[Project]:
        stmt = select(Project).order_by(Project.created_at.desc()).limit(limit).offset(offset)
        if status:
            stmt = stmt.where(Project.status == status)
        return self.db.scalars(stmt).all()

    def slug_exists(self, slug: str) -> bool:
        return self.db.scalar(select(func.count()).select_from(Project).where(Project.slug == slug)) > 0

    def counts_by_status(self) -> dict[str, int]:
        rows = self.db.execute(select(Project.status, func.count()).group_by(Project.status)).all()
        return {status.value: count for status, count in rows}

    def delete(self, project: Project) -> None:
        self.db.delete(project)


class TaskRepository:
    def __init__(self, db: Session):
        self.db = db

    def list_for_project(self, project_id: str) -> Sequence[Task]:
        return self.db.scalars(select(Task).where(Task.project_id == project_id).order_by(Task.priority, Task.created_at)).all()


class AgentRepository:
    def __init__(self, db: Session):
        self.db = db

    def list(self) -> Sequence[Agent]:
        return self.db.scalars(select(Agent).order_by(Agent.phase, Agent.name)).all()

    def upsert(self, **fields) -> Agent:
        agent = self.db.get(Agent, fields["id"])
        if agent is None:
            agent = Agent(**fields)
            self.db.add(agent)
        else:
            for k, v in fields.items():
                setattr(agent, k, v)
        return agent


class ActivityRepository:
    def __init__(self, db: Session):
        self.db = db

    def add(self, **fields) -> ActivityLog:
        entry = ActivityLog(**fields)
        self.db.add(entry)
        self.db.flush()
        return entry

    def recent(self, *, project_id: str | None = None, limit: int = 100) -> Sequence[ActivityLog]:
        stmt = select(ActivityLog).order_by(ActivityLog.id.desc()).limit(limit)
        if project_id:
            stmt = stmt.where(ActivityLog.project_id == project_id)
        return self.db.scalars(stmt).all()


class MemoryRepository:
    def __init__(self, db: Session):
        self.db = db

    def set(self, project_id: str, namespace: str, key: str, value) -> ProjectMemory:
        item = self.db.scalar(
            select(ProjectMemory).where(
                ProjectMemory.project_id == project_id, ProjectMemory.namespace == namespace, ProjectMemory.key == key
            )
        )
        if item is None:
            item = ProjectMemory(project_id=project_id, namespace=namespace, key=key, value=value)
            self.db.add(item)
        else:
            item.value = value
        self.db.flush()
        return item

    def get_namespace(self, project_id: str, namespace: str) -> dict:
        rows = self.db.scalars(
            select(ProjectMemory).where(ProjectMemory.project_id == project_id, ProjectMemory.namespace == namespace)
        ).all()
        return {r.key: r.value for r in rows}


class SettingsRepository:
    def __init__(self, db: Session):
        self.db = db

    def get(self, key: str) -> AppSetting | None:
        return self.db.get(AppSetting, key)

    def all(self) -> Sequence[AppSetting]:
        return self.db.scalars(select(AppSetting)).all()

    def set(self, key: str, value: str | None, *, is_secret: bool = False) -> AppSetting:
        item = self.db.get(AppSetting, key)
        if item is None:
            item = AppSetting(key=key, value=value, is_secret=is_secret)
            self.db.add(item)
        else:
            item.value, item.is_secret = value, is_secret
        self.db.flush()
        return item

    def delete(self, key: str) -> None:
        item = self.db.get(AppSetting, key)
        if item:
            self.db.delete(item)


class LLMUsageRepository:
    def __init__(self, db: Session):
        self.db = db

    def add(self, **fields) -> LLMUsage:
        row = LLMUsage(**fields)
        self.db.add(row)
        self.db.flush()
        return row

    def summary(self, project_id: str | None = None) -> dict:
        stmt = select(
            func.count(LLMUsage.id),
            func.coalesce(func.sum(LLMUsage.input_tokens), 0),
            func.coalesce(func.sum(LLMUsage.output_tokens), 0),
            func.sum(LLMUsage.estimated_cost_usd),
        )
        if project_id:
            stmt = stmt.where(LLMUsage.project_id == project_id)
        calls, tin, tout, cost = self.db.execute(stmt).one()
        return {"calls": calls, "input_tokens": int(tin), "output_tokens": int(tout),
                "estimated_cost_usd": round(cost, 6) if cost is not None else None}
