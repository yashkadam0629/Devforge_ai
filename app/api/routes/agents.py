"""Agent catalogue + system status endpoints."""
from __future__ import annotations

from fastapi import APIRouter, Depends
from sqlalchemy import text
from sqlalchemy.orm import Session

from app.api.schemas import ActivityOut, AgentOut
from app.database.database import get_db
from app.database.repositories import ActivityRepository, AgentRepository, LLMUsageRepository, ProjectRepository
from app.orchestration.event_manager import event_manager
from app.services.llm_service import get_llm_service

router = APIRouter(prefix="/api", tags=["agents", "system"])


@router.get("/agents", response_model=list[AgentOut])
def list_agents(db: Session = Depends(get_db)):
    return AgentRepository(db).list()


@router.get("/activity", response_model=list[ActivityOut])
def recent_activity(limit: int = 50, db: Session = Depends(get_db)):
    return ActivityRepository(db).recent(limit=min(max(limit, 1), 500))


@router.get("/system/status")
def system_status(db: Session = Depends(get_db)):
    try:
        db.execute(text("SELECT 1"))
        db_ok = True
    except Exception:  # pragma: no cover
        db_ok = False
    counts = ProjectRepository(db).counts_by_status()
    agents = AgentRepository(db).list()
    providers = get_llm_service().available_providers()
    return {
        "database": "ok" if db_ok else "error",
        "llm_providers": providers,
        "llm_ready": any(p["configured"] for p in providers.values()),
        "websocket_clients": event_manager.subscriber_count(),
        "projects": {
            "total": sum(counts.values()),
            "active": counts.get("running", 0) + counts.get("paused", 0) + counts.get("awaiting_approval", 0),
            "completed": counts.get("completed", 0),
            "failed": counts.get("failed", 0),
            "draft": counts.get("draft", 0),
        },
        "agents": {"total": len(agents), "implemented": sum(a.implemented for a in agents)},
        "llm_usage": LLMUsageRepository(db).summary(),
    }
