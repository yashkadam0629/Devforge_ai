# DevForge AI

**From Idea to Production. Powered by AI Agents.**

DevForge AI turns a plain-language application idea into a tested, documented, deployable web application. Eighteen specialised Python agents do the work, coordinated by a central orchestrator, while you watch, answer questions and approve risky steps from a dashboard built in plain HTML, CSS and JavaScript.

> **Status: all 8 phases are complete, and 156 automated tests pass.** The tests drive the agents with a scripted model plugged into the real LLM service. Generated code really runs in the sandbox, and the generated applications are imported and exercised. The platform **has not yet been run against a live LLM provider**, because no API key was available while it was built. Use **Settings → Test** to check your key, then start with a small project. See [DEVELOPMENT_PROGRESS.md](DEVELOPMENT_PROGRESS.md) for the phase-by-phase record.

---

## Quick start

**Windows:** unzip, open the `devforge_ai` folder and double-click **`start.bat`**. It checks for Python 3.11+, creates `.venv`, installs dependencies (first run only), starts the server and opens http://127.0.0.1:8000. Keep that window open while you use DevForge. **macOS/Linux:** `sh start.sh`.

The page only loads **while that server window is running**. "This site can't be reached" means the server isn't running, or it stopped with an error; the window shows why.

Manual steps:

```bash
python -m venv .venv && source .venv/bin/activate        # Windows: .venv\Scripts\activate
pip install -r requirements.txt
python scripts/setup.py                                   # creates .env, the database and the folders
# put at least one LLM key in .env (GROQ_API_KEY, OPENAI_API_KEY, ANTHROPIC_API_KEY or GEMINI_API_KEY),
# or add it later in the Settings page
uvicorn app.main:app --reload
```

Open **http://127.0.0.1:8000**. The interactive API docs are at `/docs`.

1. **New Project**: describe the app, then click **Generate Application**.
2. **Live Workspace**: watch the agents work. Answer the Project Manager's clarifying questions. If Docker isn't available, approve host execution so tests can run.
3. **Code Workspace** and **Testing**: review the generated code, tests, fixes and security findings.
4. **Deployment**: once every readiness check is green, choose a provider, read the exact commands, and confirm.
5. **Request a change** (in the workspace): for example "Add user authentication". Only the affected files change, and the tests run again.

Command-line alternative: `python scripts/run_core_agents.py "Build a simple task management application."`

### Docker

```bash
cp .env.example .env            # add an LLM key
docker compose up --build       # DevForge + PostgreSQL on http://localhost:8000
```

For the strongest sandbox, build the runner image (`docker build -f deployment/runner.Dockerfile -t devforge-runner .`), set `SANDBOX_MODE=docker`, and see the commented Docker-socket line in `docker-compose.yml`.

### Tests

```bash
pytest            # 156 tests, about 1–2 minutes; runs generated code in the sandbox
```

---

## How it works

```
idea ─► Project Manager ─► Research (RAG) ─► Architect ─┬─► UI/UX ──► Frontend ─┐
                                                        └─► Database ─► Backend ─┴─► Integration ─► Dependency
        ┌───────────────────────────────────────────────────────────────────────────────┘
        ├─► Testing ⇄ Debugging (self-healing loop) ─┐
        ├─► Code Review · Security · Performance ────┼─► Documentation ─► Deployment (prepares; deploys only on approval)
Memory + Supervisor agents run around every step; a checkpoint is saved at every stage.
```

| Agent | What it really does |
|---|---|
| Project Manager | Requirements, clarifying questions with default assumptions, tasks assigned to real agents (no dependency loops), milestones |
| Research | Hybrid search over `knowledge_base/`; citations are checked in code, and unsupported recommendations are marked unverified |
| System Architect | Modules, folder structure, API contract; checks consistency and that no JS framework is used |
| UI/UX Designer | Pages, navigation, palette, typography, components; checks WCAG text contrast in code |
| Database Engineer | Schema designed by the model and validated; SQLAlchemy models generated from it and test-imported; SQLite and PostgreSQL migrations; additive-only schema changes |
| Frontend Developer | Plain HTML, CSS and JavaScript; checks links, that every API call exists in the contract, and that no framework is used |
| Backend Developer | FastAPI on top of the generated models; checks imports and that every contract endpoint is implemented |
| Integration | Compares frontend calls with real backend routes, starts the app in the sandbox to probe it, makes targeted fixes |
| Dependency | Maps imports to packages from the real environment; finds missing, unused and conflicting packages; pins versions |
| Testing | Deterministic fixtures and smoke tests plus model-written API tests, run with pytest in the sandbox, with coverage |
| Debugging | Root cause from the stack trace; the fix is tested in an isolated copy against the full regression suite before it's applied; retry limits |
| Code Reviewer | Static analysis plus a logic review by the model, with findings tied to real file lines |
| Security | Secrets, insecure configuration, unsafe APIs, missing auth checks, dependency vulnerabilities from PyPI advisory data |
| Performance | Measured endpoint latency, N+1 queries, list endpoints without limits, missing indexes, blocking I/O |
| Documentation | README, plus API docs generated from the app's real OpenAPI schema, architecture (Mermaid diagram) and setup docs |
| Deployment | Dockerfile (non-root), compose, `.env.example`, Fly.io and Render configs, validated; readiness gate |
| Memory | Permanent project memory: decisions, files, tasks, errors, debugging attempts |
| Supervisor | Dependency checks, file locks between agents running at the same time, retry decisions, escalations, end-of-run consistency check |

## Safety and honesty by design

- **No arbitrary execution on your machine.** Generated code runs only in the sandbox: a throw-away copy of the project, a scrubbed environment (your API keys never reach it), timeouts, CPU, memory and file limits, and no network (Docker `--network none`, or a Linux network namespace). Without Docker, host execution needs your approval for each project.
- **Human in the loop:** clarifying questions, architecture approval (optional), high-risk change requests, deleting projects, restoring versions, host execution, and every deployment (a two-step plan, then confirm).
- **No invented results:** tests that couldn't run are reported as not run; dependency scans that couldn't reach PyPI say "unavailable"; token counts come from provider responses; costs are shown only if you add prices to `llm_pricing.json`; agents that are switched off show as skipped, never as completed.
- **API keys** come from `.env` or are stored encrypted (Fernet) from the Settings page, and are only ever shown masked.

## Configuration

Everything is in `.env` (see `.env.example`): the LLM provider, keys and models; `DATABASE_URL` (SQLite by default, or `postgresql+psycopg://…`); sandbox mode and limits; the embedding backend; and execution limits. Prices for cost estimates go in `llm_pricing.json`:

```json
{ "openai:gpt-4o-mini": { "input_per_million": 0.15, "output_per_million": 0.60 } }
```

## API (main endpoints)

| Area | Endpoints |
|---|---|
| Projects | `POST/GET /api/projects`, `GET/DELETE /api/projects/{id}` |
| Workflow | `POST /start`, `/pause`, `/resume`, `GET /workflow`, `POST /approvals/{task_id}`, `GET /tasks` |
| Agents | `GET /agents`, `POST /agents/{agent}/run`, `GET /agents/{agent}/output`, `GET /agents/{agent}/executions` |
| Code | `GET /files`, `/files/content`, `/files/history`, `/download`, `POST /files/regenerate` |
| Versions | `GET/POST /versions`, `GET /versions/{n}/download`, `POST /versions/{n}/restore?confirm=true` |
| Changes | `POST /modify`, `GET /changes`, `POST /changes/{id}/apply` |
| Quality | `GET /tests`, `POST /tests/run`, `GET /debug-history`, `GET /logs`, `GET /usage`, `GET /usage/agents` |
| Deployment | `GET /deployment`, `POST /deploy`, `POST /deployments/{id}/approve?confirm=true`, `POST /deployments/{id}/reject` |
| Sandbox | `GET /sandbox`, `POST /sandbox/approve-host` |
| Memory | `GET /memory`, `GET /memory/{namespace}` |
| Platform | `GET/PUT /api/settings`, `POST /api/settings/test-llm`, `GET/POST /api/knowledge`, `GET /api/knowledge/search`, `GET /api/system/status` |
| Realtime | `WS /ws`, `WS /ws/{project_id}` |

All project endpoints are under `/api/projects/{id}`. Errors always have the shape `{"error", "message", "details"}`.

## Project layout

```
app/
  agents/          18 agents (one file each) + base_agent.py + contracts.py
  orchestration/   orchestrator, task_scheduler, workflow_manager, agent_registry, event_manager, hooks, report
  services/        llm_service, code_generator, file_manager, execution_service, change_service,
                   version_service, self_healing, deployment_service, project_service, settings_service, …
  rag/             document_loader, document_chunker, embedding_service, vector_store, retriever, rag_engine
  security/        sandbox, path_validator, secret_manager
  database/        database, models (14 tables), repositories
  api/             routes/ (projects, agents, settings, knowledge), websocket, schemas
  utils/           validators, static_analysis, exceptions
frontend/          8 pages (HTML/CSS/vanilla JS)
knowledge_base/    approved documents for retrieval
generated_projects/ one isolated folder per project
tests/             156 tests
deployment/        runner.Dockerfile (sandbox image)
```

## Known limitations

- **No live LLM run yet.** Every prompt has been tested only against a scripted provider. Expect to tune prompts after the first real runs; repair loops and validation are designed to absorb model quirks.
- **Docker** sandbox and Docker deployments couldn't be run in the build environment because no daemon was running. The host-mode sandbox was fully tested.
- **Browser (Playwright) tests** for generated apps are reported as skipped until a sandbox image with a browser is provided.
- **Windows:** generated code runs with a time limit and in a temporary copy of the project, but without the network block or CPU/memory limits available on Linux. The approval prompt says so. Install Docker Desktop for full isolation.
- **Local embeddings** without sentence-transformers are lexical and sub-word similarity, not deep semantic search. Install `sentence-transformers` for dense embeddings.
- **The app has no user accounts.** It's a single-user, self-hosted tool; put it behind your own authentication if you expose it.
- The schema is created with `create_all`. Alembic isn't wired up for the platform's own database yet.
