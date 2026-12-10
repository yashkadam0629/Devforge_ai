"""Realistic model outputs for a small task-manager app, used by the agent tests."""
from __future__ import annotations

import re

REQUIREMENTS = {
    "summary": "A simple web app to create, complete and delete personal tasks.",
    "app_type": "task management web application",
    "user_roles": ["user"],
    "functional_requirements": [
        {"id": "FR-1", "title": "Create task", "description": "User can add a task with a title.", "priority": "must"},
        {"id": "FR-2", "title": "List tasks", "description": "User sees all tasks, newest first.", "priority": "must"},
        {"id": "FR-3", "title": "Complete task", "description": "User can mark a task done.", "priority": "must"},
        {"id": "FR-4", "title": "Delete task", "description": "User can delete a task.", "priority": "should"},
    ],
    "non_functional_requirements": [
        {"id": "NFR-1", "title": "Responsive", "description": "Works on mobile and desktop.", "priority": "must"}],
    "missing_information": [{"question": "Do tasks need due dates?", "why_it_matters": "Affects schema",
                             "default_assumption": "No due dates in v1"}],
    "assumptions": ["Single user, no login in v1"],
    "tasks": [
        {"id": "T1", "title": "Research stack", "description": "x", "agent_id": "research", "depends_on": []},
        {"id": "T2", "title": "Design architecture", "description": "x", "agent_id": "architecture", "depends_on": ["T1"]},
        {"id": "T3", "title": "Design UI", "description": "x", "agent_id": "uiux", "depends_on": ["T2"]},
        {"id": "T4", "title": "Design DB", "description": "x", "agent_id": "database", "depends_on": ["T2"]},
        {"id": "T5", "title": "Build frontend", "description": "x", "agent_id": "frontend", "depends_on": ["T3"]},
        {"id": "T6", "title": "Build backend", "description": "x", "agent_id": "backend", "depends_on": ["T4"]},
        {"id": "T7", "title": "Test", "description": "x", "agent_id": "testing", "depends_on": ["T5", "T6"]},
        {"id": "T8", "title": "Docs", "description": "x", "agent_id": "documentation", "depends_on": ["T7"]},
    ],
    "milestones": [{"id": "M1", "name": "Design", "description": "Specs", "task_ids": ["T1", "T2", "T3", "T4"]},
                   {"id": "M2", "name": "Build", "description": "Code", "task_ids": ["T5", "T6", "T7", "T8"]}],
}

RESEARCH = {
    "recommendations": [
        {"category": "backend_framework", "choice": "FastAPI", "rationale": "Async, typed", "citations": ["S1", "S99"]},
        {"category": "database", "choice": "SQLite", "rationale": "Zero setup", "citations": []},
        {"category": "frontend", "choice": "HTML, CSS, vanilla JavaScript", "rationale": "No build step", "citations": ["S2"]},
        {"category": "testing", "choice": "pytest", "rationale": "Standard", "citations": []},
    ],
    "external_apis": [],
    "libraries": [{"name": "SQLAlchemy", "purpose": "ORM", "python_package": "sqlalchemy"}],
    "technical_challenges": [{"title": "None major", "description": "Small app", "mitigation": "Keep it simple"}],
    "feasibility": {"rating": "high", "notes": "Straightforward CRUD"},
}

ARCHITECTURE = {
    "overview": "FastAPI JSON API serving a static vanilla JS frontend.",
    "style": "Layered monolith",
    "modules": [
        {"name": "tasks", "layer": "backend", "responsibility": "Task CRUD API", "depends_on": ["data"]},
        {"name": "data", "layer": "database", "responsibility": "Persistence", "depends_on": []},
        {"name": "web", "layer": "frontend", "responsibility": "Pages calling the API with fetch", "depends_on": ["tasks"]},
    ],
    "folder_structure": ["backend/app/main.py", "backend/app/routers/tasks.py", "backend/app/models.py",
                         "frontend/index.html", "frontend/css/base.css", "README.md"],
    "api_endpoints": [
        {"method": "GET", "path": "/api/tasks", "summary": "List tasks", "module": "tasks", "response": "Task[]"},
        {"method": "POST", "path": "/api/tasks", "summary": "Create task", "module": "tasks",
         "request_body": {"title": "str"}, "response": "Task"},
        {"method": "PATCH", "path": "/api/tasks/{task_id}", "summary": "Update task", "module": "tasks",
         "request_body": {"done": "bool"}, "response": "Task"},
        {"method": "DELETE", "path": "/api/tasks/{task_id}", "summary": "Delete task", "module": "tasks", "response": "204"},
    ],
    "entities": [{"name": "Task", "description": "A to-do item", "relationships": []}],
    "frontend_backend_communication": "JSON over fetch to /api",
    "auth_strategy": "None in v1",
    "python_dependencies": ["fastapi", "sqlalchemy", "uvicorn"],
}

UI = {
    "design_principles": ["Clarity"],
    "palette": {"primary": "#6366f1", "secondary": "#22d3ee", "background": "#0f172a", "surface": "#1e293b",
                "text": "#f8fafc", "muted": "#94a3b8", "success": "#22c55e", "warning": "#f59e0b", "danger": "#ef4444"},
    "typography": {"font_family": "system-ui, sans-serif", "base_size_px": 16},
    "navigation": [{"label": "Tasks", "page_id": "tasks"}],
    "pages": [{"id": "tasks", "title": "Tasks", "filename": "index.html", "purpose": "Manage tasks",
               "layout": "Single column", "sections": ["Add form", "Task list"], "components": ["TaskItem"],
               "api_endpoints": ["GET /api/tasks", "POST /api/tasks", "PATCH /api/tasks/{id}", "DELETE /api/tasks/{id}"]}],
    "components": [{"name": "TaskItem", "description": "Row with checkbox", "states": ["default", "done"]}],
    "responsive": {"breakpoints": {"mobile": 0, "desktop": 1024}, "strategy": "Mobile first"},
}

DATABASE = {
    "tables": [{"name": "tasks", "description": "To-do items", "columns": [
        {"name": "id", "type": "integer", "primary_key": True, "nullable": False},
        {"name": "title", "type": "string", "length": 200, "nullable": False},
        {"name": "done", "type": "boolean", "default": False, "nullable": False},
        {"name": "created_at", "type": "datetime", "default": "now", "nullable": False}]}],
    "example_queries": [
        {"name": "list_tasks", "description": "Newest first", "sql": "SELECT * FROM tasks ORDER BY created_at DESC"},
        {"name": "broken", "description": "typo", "sql": "SELECT titel FROM tasks"}],
}

# ------------------------------------------------------------------ frontend files
BASE_CSS = ":root {\n" + "".join(f"  --color-{k}: {v};\n" for k, v in UI["palette"].items()) + \
    "}\nbody { margin: 0; font-family: system-ui; background: var(--color-background); color: var(--color-text); }\n" \
    "@media (max-width: 768px) { body { font-size: 15px; } }\n"
COMPONENTS_CSS = ".btn { padding: 8px 12px; border-radius: 6px; }\n.card { background: var(--color-surface); }\n"
API_JS = """window.api = (() => {
  let token = null;
  async function request(method, path, body) {
    const headers = { "Content-Type": "application/json" };
    if (token) headers.Authorization = `Bearer ${token}`;
    const res = await fetch(path, { method, headers, body: body ? JSON.stringify(body) : undefined });
    if (res.status === 204) return null;
    const data = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(data.detail || `Request failed (${res.status})`);
    return data;
  }
  return { request, get: (p) => request("GET", p), post: (p, b) => request("POST", p, b),
    put: (p, b) => request("PUT", p, b), patch: (p, b) => request("PATCH", p, b), del: (p) => request("DELETE", p),
    setToken: (t) => { token = t; }, getToken: () => token, clearToken: () => { token = null; } };
})();
"""
APP_JS = """window.app = {
  renderNav(active) { const nav = document.getElementById("main-nav"); nav.innerHTML = '<a href="index.html">Tasks</a>'; },
  requireAuth() { return true; },
  escapeHtml(s) { const d = document.createElement("div"); d.textContent = s; return d.innerHTML; },
  showToast(message) { console.log(message); },
  formatDate(v) { return new Date(v).toLocaleString(); },
  setLoading(el, on) { el.toggleAttribute("aria-busy", on); },
};
document.addEventListener("DOMContentLoaded", () => window.app.renderNav(document.body.dataset.page));
"""
INDEX_HTML = """<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>Tasks</title>
  <link rel="stylesheet" href="css/base.css">
  <link rel="stylesheet" href="css/components.css">
  <script src="js/api.js" defer></script>
  <script src="js/app.js" defer></script>
  <script src="js/pages/tasks.js" defer></script>
</head>
<body data-page="tasks">
  <nav id="main-nav"></nav>
  <main>
    <form id="task-form"><label for="title">Title</label><input id="title" required><button class="btn">Add</button></form>
    <ul id="task-list"></ul>
  </main>
</body>
</html>
"""
TASKS_JS = """document.addEventListener("DOMContentLoaded", async () => {
  const list = document.getElementById("task-list");
  async function load() {
    const tasks = await window.api.get("/api/tasks");
    list.innerHTML = tasks.map((t) => `<li data-id="${t.id}">${window.app.escapeHtml(t.title)}</li>`).join("");
  }
  document.getElementById("task-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    await window.api.post("/api/tasks", { title: document.getElementById("title").value });
    await load();
  });
  list.addEventListener("click", async (e) => {
    const id = e.target.closest("li").dataset.id;
    await window.api.patch(`/api/tasks/${id}`, { done: true });
    await window.api.del("/api/tasks/" + id);
    await load();
  });
  load();
});
"""

# ------------------------------------------------------------------ backend files
CONFIG_PY = 'import os\n\nSECRET_KEY = os.getenv("SECRET_KEY", "dev-only")\nCORS_ORIGINS = os.getenv("CORS_ORIGINS", "*").split(",")\n'
SCHEMAS_PY = '''from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field


class TaskCreate(BaseModel):
    title: str = Field(min_length=1, max_length=200)


class TaskUpdate(BaseModel):
    done: bool


class TaskOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    title: str
    done: bool
    created_at: datetime
'''
ROUTER_FULL = '''from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.orm import Session

from app.database import get_db
from app.models import Task
from app.schemas import TaskCreate, TaskOut, TaskUpdate

router = APIRouter(prefix="/api/tasks", tags=["tasks"])


@router.get("", response_model=list[TaskOut])
def list_tasks(db: Session = Depends(get_db)):
    return db.query(Task).order_by(Task.created_at.desc()).all()


@router.post("", response_model=TaskOut, status_code=status.HTTP_201_CREATED)
def create_task(body: TaskCreate, db: Session = Depends(get_db)):
    task = Task(title=body.title)
    db.add(task)
    db.commit()
    db.refresh(task)
    return task


@router.patch("/{task_id}", response_model=TaskOut)
def update_task(task_id: int, body: TaskUpdate, db: Session = Depends(get_db)):
    task = db.get(Task, task_id)
    if not task:
        raise HTTPException(404, "Task not found")
    task.done = body.done
    db.commit()
    return task
'''
ROUTER_DELETE = '''

@router.delete("/{task_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_task(task_id: int, db: Session = Depends(get_db)):
    task = db.get(Task, task_id)
    if not task:
        raise HTTPException(404, "Task not found")
    db.delete(task)
    db.commit()
'''
MAIN_PY = '''from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles

from app.config import CORS_ORIGINS
from app.database import init_db
from app.routers import tasks

FRONTEND_DIR = Path(__file__).resolve().parents[2] / "frontend"


@asynccontextmanager
async def lifespan(app: FastAPI):
    init_db()
    yield


app = FastAPI(title="Task Manager", lifespan=lifespan)
app.add_middleware(CORSMiddleware, allow_origins=CORS_ORIGINS, allow_methods=["*"], allow_headers=["*"])
app.include_router(tasks.router)
app.mount("/", StaticFiles(directory=FRONTEND_DIR, html=True), name="frontend")
'''

FRONTEND_FILES = {
    "frontend/css/base.css": BASE_CSS, "frontend/css/components.css": COMPONENTS_CSS,
    "frontend/js/api.js": API_JS, "frontend/js/app.js": APP_JS,
    "frontend/index.html": INDEX_HTML, "frontend/js/pages/tasks.js": TASKS_JS,
}
BACKEND_FILES = {
    "backend/app/__init__.py": '"""Task Manager backend."""\n', "backend/app/config.py": CONFIG_PY,
    "backend/app/schemas.py": SCHEMAS_PY, "backend/app/routers/__init__.py": "",
    "backend/app/routers/tasks.py": ROUTER_FULL + ROUTER_DELETE, "backend/app/main.py": MAIN_PY,
}

_FILE_RE = re.compile(r"^Write the file (\S+) for")


def file_responder(files: dict[str, str]):
    """Return the canned source for whichever file the prompt asks for (fenced, like real models do)."""
    def respond(_system: str, prompt: str) -> str:
        path = _FILE_RE.match(prompt).group(1)
        body = files[path] or "\n"
        return f"```\n{body}```" if path.endswith(".py") else body
    return respond


def install_all(provider, *, frontend=None, backend=None):
    provider.on("Analyse this application request", REQUIREMENTS)
    provider.on("Produce recommendations covering", RESEARCH)
    provider.on("Design the architecture for this project", ARCHITECTURE)
    provider.on("Design the UI for this application", UI)
    provider.on("Design the database for this application", DATABASE)
    provider.on(lambda s, p: p.startswith("Write the file frontend/"), file_responder(frontend or FRONTEND_FILES))
    provider.on(lambda s, p: p.startswith("Write the file backend/"), file_responder(backend or BACKEND_FILES))
    return provider
