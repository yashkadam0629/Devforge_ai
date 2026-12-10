"""Phase 4: versions/checkpoints, targeted changes, schema evolution, change requests."""
from __future__ import annotations

import copy
import subprocess
import sys

import pytest
import pytest_asyncio
from sqlalchemy import select

from app.agents.base_agent import AgentContext, AgentValidationError
from app.agents.database_agent import DatabaseAgent
from app.database.database import session_scope
from app.database.models import ProjectVersion
from app.orchestration.event_manager import EventManager
from app.orchestration.orchestrator import Orchestrator
from app.services import version_service as vs
from app.services.change_service import ChangeService
from app.services.project_service import ProjectService
from app.utils.exceptions import ValidationError
from tests import sample_outputs as S
from tests.fakes import RoutedProvider, make_llm
from tests.test_orchestrator import CORE

pytestmark = pytest.mark.asyncio

USERS_TABLE = {"name": "users", "description": "Registered users", "columns": [
    {"name": "id", "type": "integer", "primary_key": True, "nullable": False},
    {"name": "email", "type": "string", "length": 255, "unique": True, "nullable": False},
    {"name": "password_hash", "type": "string", "length": 255, "nullable": False}]}
NEW_DESIGN = copy.deepcopy(S.DATABASE)
NEW_DESIGN["tables"].append(USERS_TABLE)
NEW_DESIGN["tables"][0]["columns"].append({"name": "owner_id", "type": "integer", "foreign_key": "users.id"})
NEW_DESIGN["example_queries"] = NEW_DESIGN["example_queries"][:1]

AUTH_PLAN = {
    "summary": "Add user registration and login",
    "reasoning": "Needs a users table, auth endpoints, and a login page",
    "database_change": "Add a users table (email unique, password_hash) and nullable tasks.owner_id FK",
    "new_endpoints": [
        {"method": "POST", "path": "/api/auth/register", "summary": "Register", "module": "auth", "response": "User"},
        {"method": "POST", "path": "/api/auth/login", "summary": "Login", "module": "auth", "response": "Token"}],
    "file_changes": [
        {"path": "backend/app/routers/auth.py", "action": "create", "owner": "backend", "instructions": "Auth router"},
        {"path": "backend/app/main.py", "action": "modify", "owner": "backend", "instructions": "Include auth router"},
        {"path": "frontend/js/app.js", "action": "modify", "owner": "frontend", "instructions": "Add login helper"}],
    "risk": "medium", "major_architecture_change": False,
}

AUTH_ROUTER = '''import hashlib
import os
import secrets

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel
from sqlalchemy.orm import Session

from app.database import get_db
from app.models import User

router = APIRouter(prefix="/api/auth", tags=["auth"])


class Credentials(BaseModel):
    email: str
    password: str


def _hash(password: str, salt: bytes) -> str:
    return salt.hex() + ":" + hashlib.pbkdf2_hmac("sha256", password.encode(), salt, 200_000).hex()


@router.post("/register", status_code=status.HTTP_201_CREATED)
def register(body: Credentials, db: Session = Depends(get_db)):
    if db.query(User).filter(User.email == body.email).first():
        raise HTTPException(409, "Email already registered")
    user = User(email=body.email, password_hash=_hash(body.password, os.urandom(16)))
    db.add(user)
    db.commit()
    return {"id": user.id, "email": user.email}


@router.post("/login")
def login(body: Credentials, db: Session = Depends(get_db)):
    user = db.query(User).filter(User.email == body.email).first()
    if not user or _hash(body.password, bytes.fromhex(user.password_hash.split(":")[0])) != user.password_hash:
        raise HTTPException(401, "Invalid credentials")
    return {"access_token": secrets.token_urlsafe(32), "token_type": "bearer"}
'''
MAIN_WITH_AUTH = S.MAIN_PY.replace("from app.routers import tasks", "from app.routers import auth, tasks").replace(
    "app.include_router(tasks.router)", "app.include_router(tasks.router)\napp.include_router(auth.router)")
APP_JS_WITH_LOGIN = S.APP_JS + '\nwindow.app.login = async (email, password) => {\n  const r = await window.api.post("/api/auth/login", { email, password });\n  window.api.setToken(r.access_token);\n};\n'


def install_change(provider, plan=AUTH_PLAN):
    provider.on(lambda s, p: p.startswith("Change request:"), plan)
    provider.on("Return the COMPLETE updated design", NEW_DESIGN)
    files = {"backend/app/routers/auth.py": AUTH_ROUTER, "backend/app/main.py": MAIN_WITH_AUTH,
             "frontend/js/app.js": APP_JS_WITH_LOGIN}
    provider.on(lambda s, p: p.startswith(("Modify the file", "Create the file")),
                lambda s, p: files[p.split()[3].rstrip(".")])
    return provider


@pytest_asyncio.fixture()
async def built(client):
    with session_scope() as db:
        pid = ProjectService(db).create(name="Changeable", description="Build a simple task management application.",
                                        llm_provider="groq").id
    provider = S.install_all(RoutedProvider())
    orch = Orchestrator(events=EventManager(), llm=make_llm(provider), workflow=CORE)
    from app.services.version_service import CheckpointHook
    orch.hooks.append(CheckpointHook())
    await orch.start(pid)
    await orch.wait(pid, timeout=60)
    return pid, provider


async def test_checkpoints_created_during_workflow(built):
    pid, _ = built
    labels = [v["label"] for v in vs.list_versions(pid)]
    assert labels[0] == "Initial architecture" and labels[-1] == "Final application"
    assert set(labels) == {"Initial architecture", "Database designed", "Frontend generated", "Backend generated",
                           "Final application"}


async def test_restore_version_is_reversible(built):
    pid, provider = built
    ctx = AgentContext.for_project(pid, llm=make_llm(provider), events=EventManager())
    original_main = ctx.files.read("backend/app/main.py")
    v = vs.create_checkpoint(pid, "known good")
    ctx.files.write("backend/app/main.py", "broken = True\n", overwrite=True)
    ctx.files.write("frontend/extra.html", "<html></html>")
    with pytest.raises(ValidationError):
        vs.restore_version(pid, v.number, approved=False)
    result = vs.restore_version(pid, v.number, approved=True)
    assert ctx.files.read("backend/app/main.py") == original_main and not ctx.files.exists("frontend/extra.html")
    assert vs.version_bytes(pid, result["safety_checkpoint"])  # the broken state was saved before restoring


async def test_add_authentication_to_existing_project(built, tmp_path):
    """Spec test case 2: memory retrieved, relevant files identified, additive migration,
    targeted edits only, existing functionality preserved, results reported."""
    pid, provider = built
    install_change(provider)
    svc = ChangeService(pid, llm=make_llm(provider), events=EventManager())
    untouched_before = AgentContext.for_project(pid, llm=make_llm(provider)).files.read("frontend/index.html")

    record = await svc.plan("Add user authentication to my existing project.")
    assert record["status"] == "planned"
    plan_prompt = next(p for _, p in provider.calls if p.startswith("Change request:"))
    assert "backend/app/routers/tasks.py" in plan_prompt and "Build a simple task management" in plan_prompt  # memory + code search

    record = await svc.apply(record["id"], run_quality=False)
    assert record["status"] == "applied", record["result"]
    ctx = AgentContext.for_project(pid, llm=make_llm(provider))
    files = ctx.files
    migration = files.read("database/migrations/0002_add_a_users_table_email_unique_password.sqlite.sql")
    assert "CREATE TABLE users" in migration and "ALTER TABLE tasks ADD COLUMN owner_id INTEGER" in migration
    assert "CREATE TABLE tasks" not in migration
    assert "class User(Base)" in files.read("backend/app/models.py")
    assert files.read("frontend/index.html") == untouched_before  # only planned files touched
    arch = ctx.get_output("architecture")
    assert any(e["path"] == "/api/auth/login" for e in arch["api_endpoints"])
    assert "Add user authentication" in " ".join(ctx.original_request["change_requests"])
    assert record["result"]["checkpoint_version"] >= 1
    history = [h for h in files.history("backend/app/main.py")]
    assert len(history) == 2 and history[-1].change_summary.endswith("(+2/-1 lines)")

    # existing tasks API still works and the new auth endpoints work
    script = (
        "import sys, os; sys.path.insert(0, 'backend'); os.environ['DATABASE_URL']='sqlite:///" + str(tmp_path / "a.db") + "'\n"
        "from fastapi.testclient import TestClient\nfrom app.main import app\n"
        "with TestClient(app) as c:\n"
        "    assert c.post('/api/tasks', json={'title': 'still works'}).status_code == 201\n"
        "    assert c.post('/api/auth/register', json={'email': 'a@b.c', 'password': 'pw12345'}).status_code == 201\n"
        "    assert c.post('/api/auth/login', json={'email': 'a@b.c', 'password': 'pw12345'}).json()['access_token']\n"
        "    assert c.post('/api/auth/login', json={'email': 'a@b.c', 'password': 'nope'}).status_code == 401\n"
        "print('ok')")
    proc = subprocess.run([sys.executable, "-c", script], cwd=ctx.workspace, capture_output=True, text=True, timeout=60)
    assert proc.returncode == 0 and "ok" in proc.stdout, proc.stderr


async def test_plan_is_repaired_when_it_touches_generated_models(built):
    pid, provider = built
    bad = copy.deepcopy(AUTH_PLAN)
    bad["file_changes"].append({"path": "backend/app/models.py", "action": "modify", "owner": "backend",
                                "instructions": "add User"})
    bad["file_changes"].append({"path": "frontend/ghost.js", "action": "modify", "owner": "frontend", "instructions": "x"})
    install_change(provider, plan=None)
    provider.routes.insert(0, (lambda s, p: p.startswith("Change request:"), [bad, AUTH_PLAN]))
    record = await ChangeService(pid, llm=make_llm(provider), events=EventManager()).plan("Add auth")
    assert len(record["plan"]["file_changes"]) == 3
    repair = [p for _, p in provider.calls if p.startswith("Change request:") and "previous answer" in p][0]
    assert "generated by the Database Engineer" in repair and "frontend/ghost.js does not exist" in repair


async def test_high_risk_change_needs_approval(built):
    pid, provider = built
    risky = {**AUTH_PLAN, "risk": "high", "major_architecture_change": True}
    install_change(provider, plan=risky)
    svc = ChangeService(pid, llm=make_llm(provider), events=EventManager())
    record = await svc.plan("Rewrite everything as microservices")
    assert record["status"] == "awaiting_approval"
    with pytest.raises(ValidationError):
        await svc.apply(record["id"])
    done = await svc.apply(record["id"], approved=True, run_quality=False)
    assert done["status"] == "applied"


async def test_schema_evolution_rejects_destructive_changes(built):
    pid, provider = built
    destructive = copy.deepcopy(S.DATABASE)
    destructive["tables"][0]["columns"] = [c for c in destructive["tables"][0]["columns"] if c["name"] != "done"]
    destructive["example_queries"] = []
    provider.on("Return the COMPLETE updated design", destructive)
    ctx = AgentContext.for_project(pid, llm=make_llm(provider), events=EventManager())
    with pytest.raises(AgentValidationError) as exc:
        await DatabaseAgent().evolve(ctx, "drop the done column")
    assert "tasks.done was removed" in str(exc.value.details)
