"""DevForge AI – FastAPI application entry point.

Run:  uvicorn app.main:app --reload
"""
from __future__ import annotations

import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles

from app.api.routes import agents, knowledge, projects, settings as settings_routes
from app.api.websocket import router as ws_router
from app.config.settings import get_settings
from app.database.database import init_db, session_scope
from app.database.repositories import AgentRepository
from app.orchestration.agent_registry import AGENT_CATALOG
from app.orchestration.event_manager import event_manager
from app.orchestration.orchestrator import recover_interrupted_runs
from app.services.logging_service import configure_logging
from app.utils.exceptions import DevForgeError

logger = logging.getLogger("devforge")


def seed_agents() -> None:
    with session_scope() as db:
        repo = AgentRepository(db)
        for spec in AGENT_CATALOG:
            repo.upsert(id=spec.id, name=spec.name, description=spec.description,
                        module=spec.module, phase=spec.phase, implemented=spec.implemented)


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings = get_settings()
    settings.ensure_directories()
    configure_logging(settings.logs_dir, debug=settings.debug)
    init_db()
    seed_agents()
    logger.info("DevForge AI started (env=%s)", settings.app_env)
    await event_manager.emit("system.started", "DevForge AI backend started.")
    for project_id in recover_interrupted_runs():
        await event_manager.emit("workflow.recovered", "Workflow was interrupted by a restart and is now paused; "
                                 "resume it to continue.", level="warning", project_id=project_id)
    yield
    logger.info("DevForge AI shutting down")


def create_app() -> FastAPI:
    settings = get_settings()
    app = FastAPI(
        title="DevForge AI",
        description="From Idea to Production. Powered by AI Agents.",
        version="0.1.0",
        lifespan=lifespan,
    )
    app.add_middleware(CORSMiddleware, allow_origins=settings.cors_origins, allow_credentials=False,
                       allow_methods=["*"], allow_headers=["*"])

    @app.exception_handler(DevForgeError)
    async def _devforge_error(_: Request, exc: DevForgeError):
        return JSONResponse(status_code=exc.status_code,
                            content={"error": exc.code, "message": exc.message, "details": exc.details})

    @app.exception_handler(RequestValidationError)
    async def _validation_error(_: Request, exc: RequestValidationError):
        errors = [{"field": ".".join(str(p) for p in e["loc"][1:]), "message": e["msg"]} for e in exc.errors()]
        return JSONResponse(status_code=422, content={"error": "validation_error",
                                                      "message": "Invalid request", "details": {"errors": errors}})

    @app.exception_handler(Exception)
    async def _unhandled(_: Request, exc: Exception):
        logger.exception("Unhandled error")
        return JSONResponse(status_code=500, content={"error": "internal_error",
                                                      "message": "Unexpected server error", "details": {}})

    @app.get("/api/health", tags=["system"])
    def health():
        return {"status": "ok", "app": settings.app_name, "version": app.version}

    app.include_router(projects.router)
    app.include_router(agents.router)
    app.include_router(settings_routes.router)
    app.include_router(knowledge.router)
    app.include_router(ws_router)

    @app.get("/", include_in_schema=False)
    def root():
        return RedirectResponse("/ui/dashboard.html")

    app.mount("/ui", StaticFiles(directory=settings.frontend_dir, html=True), name="ui")
    return app


app = create_app()
