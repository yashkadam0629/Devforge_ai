# DevForge AI – Development Progress

**All 8 phases complete: 18/18 agents implemented, 156 tests passing.** The one open item is a first run
against a live LLM provider (no API key was available while building); see "Known limitations" in the README.

| Phase | Scope | Status |
|---|---|---|
| 1 | Foundation: structure, config, FastAPI, DB, LLM service, basic dashboard | ✅ Complete |
| 2 | Core agents: Project Manager, Research, Architecture, UI/UX, Database, Frontend, Backend | ✅ Complete |
| 3 | Orchestration: orchestrator, scheduler, workflow manager, task states, parallelism | ✅ Complete |
| 4 | Code generation: versions/checkpoints, targeted modification, natural-language changes, export | ✅ Complete |
| 5 | Quality: sandbox, code review, testing, debugging loop, security, performance | ✅ Complete |
| 6 | Intelligence: embedding RAG, memory agent, supervisor, dependency agent | ✅ Complete |
| 7 | Advanced dashboard: live workspace, agent monitor, code workspace, testing | ✅ Complete |
| 8 | Deployment: Docker, deployment agent, docs agent, end-to-end validation | ✅ Complete |

---

## Phase 8 – Deployment, documentation and end-to-end validation (complete)

### Delivered
- **Documentation agent**:
  - The API reference is generated from the app's **real OpenAPI schema** (the app is imported in the sandbox). If that's not possible it falls back to the API contract and says so.
  - Architecture docs with a Mermaid module diagram, tables and relationships; setup docs with the environment variables found in the code.
  - The README states the real test status. The model writes only the overview, features and usage, and any API path it mentions must exist (a made-up `/api/export` was caught and repaired in testing).
- **Deployment agent**:
  - Writes a non-root Dockerfile with a healthcheck, `.dockerignore`, `docker-compose.yml` (adds PostgreSQL when the project uses it), an `.env.example` with placeholders only, plus Fly.io (`fly.toml`), Render (`render.yaml`), a `deploy.sh` and a deployment README.
  - All of these are validated: Dockerfile rules, YAML/TOML parsing, secret scan.
  - The readiness gate requires tests, security, dependencies and configuration to pass, plus `docker build` when a daemon is available.
- **`services/deployment_service.py`**: deploying takes two explicit steps. First a plan with the exact commands, recorded as `awaiting_approval`; then confirmation with `confirm=true`. Supported targets are local Docker and Fly.io (needs `flyctl` and `FLY_API_TOKEN`); Render is manual from Git. Missing tools or credentials are reported as failures with the reason, and deployment history and logs are kept.
- **Soft ordering** in the scheduler (`waits_for`): Documentation waits for Testing and Security to finish without needing them to pass, so the docs always state the final status. The workflow diagram shows these links dashed.
- **Deployment page**: readiness checks, build and configuration status, provider choice with availability, a confirmation panel showing the commands, and history with logs.
- **Platform packaging**: a `Dockerfile` for DevForge itself (non-root, healthcheck), `docker-compose.yml` with PostgreSQL, a sandbox runner image (`deployment/runner.Dockerfile`), `.dockerignore`, and the PostgreSQL driver in `requirements.txt`.
- The change service now uses the same LLM as the orchestrator.

### End-to-end validation (`tests/test_end_to_end.py`, all through the HTTP API)
- **Test case 1 + 3**:
  - Idea in, then all **15** workflow steps complete with the Memory, Supervisor and checkpoint hooks running. A bug planted in the backend is found by testing; the first fix is rejected because it breaks another test, and the second is applied.
  - Docs are generated from the real OpenAPI schema, the README shows "8/8 tests passed", and the final report and the "Final application" checkpoint exist.
  - Deployment readiness is green. The deploy is planned, refused without confirmation, then attempted after confirmation; without Docker it's honestly recorded as failed with the reason. A Render deploy can be rejected.
- **Test case 2** (through the API, same run): "Add user authentication to my existing project" is planned and applied with an additive migration, and the quality steps re-run automatically. Testing and Security still pass, and the `User` model exists.
- Deploying an unprepared project or to an unknown provider is refused. The platform's Docker files are valid.
- **Browser check**: a full 15-step demo project was seeded and the Deployment and Workspace pages were screenshotted, with no console errors. The workflow diagram was fixed to fit all nine columns and to place soft-ordered steps correctly.

### Final verification
- `pytest`: **156 passed** in about 80 seconds.
---

## Phase 7 – Advanced dashboard (complete)

All pages are plain HTML, CSS and vanilla JavaScript. Every number shown comes from the API, and live updates arrive over the per-project WebSocket.

### Delivered
- **Live Workspace** (`workspace.html`):
  - Completion bar, active agents, completed/pending/failed counts.
  - A diagram of the agent workflow with status lights and attempt counts; click an agent to see its logs.
  - Start, pause, resume, restart and download buttons.
  - An **approval panel** for each kind of approval: clarifying questions (answers form, with the default assumption shown), architecture (approve, or reject with feedback), and running code on this machine (allow or decline).
  - The live development log, natural-language change requests with their status and approval, and AI usage per agent (calls and tokens from provider responses; cost only shown if you configure prices).
- **Agent Monitoring** (`agents.html`): one card per agent showing status, current task or role, last run time, last activity and completed runs. Memory and Supervisor are shown as running alongside every step, and Debugging as called by the test loop. Click a card for its logs, executions and full validated output.
- **Code Workspace** (`code.html`):
  - File explorer and a read-only viewer with line numbers; lines with review findings are highlighted. The page states clearly that it's read-only.
  - "Ask the owning agent to change this file" calls the real targeted-change endpoint.
  - Version history per file (agent, summary, line diff), code-review results that link to the file and line, and checkpoints with download and restore.
- **Testing** (`testing.html`): total/passed/failed/skipped tests, coverage, bugs identified and resolved, security findings and the dependency scan. Also failures with their category and stack trace, debugging history, run history, and a "Run tests again" button that re-runs testing plus every step after it.
- **Settings**: on/off switches for agents. Only optional agents (Code Review, Performance) can be switched off; a switched-off agent shows as "Blocked: disabled in Settings", never as completed.
- **Dashboard**: each recent project opens its workspace.
- **API**:
  - `GET /agents/{id}/executions`, `GET /logs?agent_id=`
  - `GET /tests` (latest report, results, history, security), `GET /debug-history`
  - `GET /usage/agents`, `POST /tests/run`

### Verification
- `pytest`: **151 passed**.
- **Page checks**: every page's HTML is checked, every CSS/JS file it references exists, all dashboard JavaScript passes `node --check`, and no framework is used.
- **Monitoring endpoints**: checked against a real run with a planted bug (bugs found and resolved, two-run history, debug history `fixed` after `failed`, per-agent usage with no made-up costs).
- **Agent switches**: a required agent can't be switched off, and switched-off optional agents are skipped honestly.
- **Browser check**: two demo projects were seeded (one completed after fixing a bug, one waiting for clarifying answers) and every page was screenshotted in headless Chromium, with no console errors. The review fixed four things: diagram width, agent-card roles and text cutoff, a squeezed log layout, and auto-expanding the folder of the open file.
---

## Phase 6 – Intelligence (complete)

### Delivered
- **RAG** (`rag/`):
  - **Embeddings**: uses sentence-transformers when it's installed. Otherwise a built-in local embedder needs no downloads and is deterministic; it hashes words, word pairs and character trigrams. Results are labelled with the embedder used, so the local one is never passed off as deep semantic search.
  - **Vector store**: a persistent NumPy store using cosine similarity. It's rebuilt automatically if the embedding model changes.
  - **Hybrid search**: combines vector and BM25 keyword rankings, and drops results that are neither similar enough nor keyword-matched, so unrelated documents aren't added to prompts.
  - **Indexing**: only documents whose content changed are re-embedded, and deleted documents are removed. Every result carries its source (title, URL or path, section, chunk, scores), and `build_context()` produces numbered context for citations.
  - The **Research agent** now uses hybrid search by default.
  - **API**: `GET/POST /api/knowledge`, `POST /api/knowledge/reindex`, `GET /api/knowledge/search`. **CLI**: `scripts/seed_knowledge_base.py [files…]`.
- **Memory agent**: runs around every workflow step and stores, permanently in `project_memory`:
  - each agent's decisions as a compact summary
  - the generated files
  - completed and pending tasks
  - errors with their attempt numbers
  
  The original request, change requests and debugging attempts were already stored. `recall()` builds a project brief that the change planner now uses. `GET /api/projects/{id}/memory` shows everything.
- **Supervisor agent**: also runs around every workflow step.
  - Checks that a step's inputs exist before it starts, and gives each agent a lock on the files it owns so agents running in parallel can't overwrite each other (`FileManager` refuses conflicting writes).
  - Checks outputs beyond their schema (for example, mostly invalid generated files, or failed integration).
  - Decides whether a retry can help. A missing key or a failing security or test check is not retried; rate limits, timeouts and bad model output are.
  - Escalates problems as events and stores them in memory, and checks consistency at the end (every completed step has an output, and every file it reported exists).
- **Dependency agent**:
  - Maps imports to packages using the runtime environment's own metadata, with the model as a fallback for unknown imports (checked for valid names).
  - Finds packages missing from requirements, unused requirements, packages not installed in the execution environment, and version conflicts (`pip check`-style, using `packaging`).
  - Writes a pinned `requirements.txt` and a `requirements-dev.txt`.
- New endpoints: `GET /api/projects/{id}/sandbox` and `POST /api/projects/{id}/sandbox/approve-host`.

### Verification
- `pytest`: **141 passed**.
- **Search quality**: on the knowledge base, every test query (password storage, token auth, responsive layout, N+1 queries, containers) puts the correct section first, and an unrelated query returns nothing. Re-indexing skips unchanged documents and removes deleted ones, the index survives a reload, uploads go through the API, and path traversal is rejected.
- **Full workflow with the Memory and Supervisor agents running** (13 steps through Performance): every step completes, requirements are pinned, and memory and supervisor consistency are verified from a fresh context (as after a restart).
- **Supervisor**: a missing key is not retried and is escalated, the error is logged in memory, and conflicting file writes are blocked.
- **Dependency agent**: unknown imports are mapped through the model, and missing or uninstalled packages are flagged.
- Bug found and fixed while testing: the backend agent always added `email-validator` and `python-multipart`. They're now included only when the code needs them (EmailStr, Form or upload handling).
---

## Phase 5 – Quality assurance and secure execution (complete)

### Delivered
- **`security/sandbox.py`**: the safety rules are enforced in code.
  - Commands are argument lists built by DevForge; there is never a shell, and no command text comes from the model.
  - Code runs in a throw-away copy of the project with a scrubbed environment (no platform keys), a hard timeout that kills the whole process group, and capped output.
  - **Docker mode**: no network, 1 CPU, memory and process limits, no extra privileges, all capabilities dropped.
  - **Host mode** (when Docker is unavailable): network disabled with an unprivileged network namespace, plus CPU, memory, file-size and core-dump limits. Because the process can still read host files, host mode needs per-project approval. The orchestrator turns this into an approval step; if you decline, execution is reported as skipped and tests are never reported as passing.
- **`services/execution_service.py`**: runs pytest and parses its JUnit report. Failures are sorted into critical, functional, UI, integration, performance or security. Coverage is measured with pytest-cov, results are saved to `test_results`, and the running app can be probed for each endpoint.
- **Agents**:
  - **Integration**: compares every frontend API call (method and path) with the routes the backend actually declares, checks that `main.py` includes all routers and serves the frontend, and starts the app in the sandbox to probe it. Mismatches get one targeted fix by the owning agent, then everything is re-checked.
  - **Code Reviewer**: static analysis (unused imports, bare excepts, eval, shell injection, SQL string building, mutable defaults, long functions, XSS-prone innerHTML, accessibility, duplicated code, TODOs, secrets) plus an LLM logic review whose findings must point at a real file and line. Produces a score.
  - **Testing**: writes deterministic `conftest.py` (an isolated database per test) and smoke tests derived from the API contract, plus LLM-written API and workflow tests. Those tests are checked: at least 4 tests, the shared client fixture, no network calls, no sleeps. Browser tests are reported as skipped when the sandbox has no browser.
  - **Debugging**:
    - Diagnoses the root cause from the stack trace, then the owning agent (backend, frontend or testing) writes the fix.
    - The fix is tested in an isolated copy: first the failing test, then the full regression suite. It is committed only if nothing that used to pass now fails.
    - Each failure has a retry limit, the exact same fix is never tried twice, and every attempt is stored in `debug_history`.
    - A fix to a test file is rejected if it reduces the number of tests or assertions.
  - **Security**:
    - Checks for secrets, insecure configuration, unsafe APIs, plaintext password columns, and routes the API contract marks as auth-required that have no auth check. An LLM reviews authorization logic.
    - Checks dependencies against **PyPI's vulnerability data** (from the OSV database) for the version that will actually run. If the lookup fails, the report says "unavailable", never "clean".
    - Critical or high findings from the deterministic checks make the step fail, which blocks deployment.
  - **Performance**: measures endpoint latency in the sandbox, and flags N+1 queries, list endpoints with no limit, filters on columns without an index, blocking calls inside async code, and long functions. Recommendations are validated against real files.
- **Self-healing loop** (`services/self_healing.py`), the orchestrator's handler for the testing step: test, debug, re-test, until everything passes or the retry limit is reached. It records bugs identified and resolved; any remaining failures make the step fail, which blocks deployment while independent steps continue.

### Verification
- `pytest`: **131 passed**.
- The Phase 5 tests really execute generated code in the sandbox (host mode here: Docker isn't running in this build environment).
- **Sandbox**: no API keys reach the code, the network is unreachable, and timeouts kill the process.
- **Test case 1** (correct code): integration, testing (8/8), review, security and performance all complete.
- **Test case 3** (controlled failure): a bug in `update_task` is found. The first proposed fix breaks DELETE and is rejected by the regression run. The second diagnosis is told the first fix didn't work, the correct fix passes in isolation, and the final status is accurate: 1 bug found, 1 resolved, history `failed → fixed`.
- **Unfixable bug**: hits the retry limit, the testing step fails, deployment is blocked, and security still completes.
- **Approval**: host execution waits for approval, and declining is handled honestly.
- **Security**: blocks a hardcoded live key and a delete route with no auth check.
- **Integration**: a PUT/PATCH mismatch is found and fixed by the frontend agent.
- **Code review**: made-up line numbers are rejected.
- **Dependency scan**: an unreachable network gives "unavailable", not "clean". A live lookup against PyPI's API returned real advisories for `jinja2==2.10`.
- Bug found and fixed while testing: the self-healing loop stopped after one rejected fix even when retries remained.

### Known limitations
- Docker mode expects a `devforge-runner` image containing the generated apps' dependencies; Phase 8 adds its Dockerfile. Docker mode couldn't be run here because the daemon isn't running; host mode was fully exercised.
- Browser (Playwright) tests are reported as skipped. A runner image with Chromium is needed to enable them.
---

## Phase 4 – Code generation, versioning and continuation (complete)

### Delivered
- **`services/version_service.py`**:
  - Saves zip checkpoints of a project in `.devforge/versions/`, recorded in `project_versions`.
  - Checkpoints are created automatically by an orchestrator hook (after architecture, database, frontend, backend, integration, testing and deployment, plus "Final application"), before every change request, and on demand.
  - Restoring a version needs confirmation and first checkpoints the current state, so a restore can be undone.
- **`CodeGenerator.modify()`**: changes one file at a time. The model receives the current file and must keep everything the request doesn't mention. The result is validated and repaired, the previous version is backed up, and the line diff (+added/-removed) is recorded in the file history.
- **`DatabaseAgent.evolve()`**: schema changes for existing projects. Only additive changes are allowed; removing or retyping a column, or adding a NOT NULL column with no default, is rejected and repaired. It writes incremental migrations (`000N_<name>.{sqlite,postgresql}.sql`) for new tables, new columns (`ALTER TABLE … ADD COLUMN`) and new indexes.
- **`services/change_service.py`**: natural-language changes.
  - It searches the project's own code for the most relevant files and builds a change plan. The plan is checked: it may only modify existing files, create files only where allowed, and never hand-edit the generated models; ownership is checked too.
  - High-risk or major architecture changes wait for approval.
  - Applying a change: checkpoint, then the migration, then the new endpoints added to the API contract, then the backend files, then the frontend files, each checked by its developer agent.
  - Afterwards the quality agents are re-run through `Orchestrator.rerun_nodes()`, which re-runs the given steps plus everything after them.
- **API**:
  - Files and history: `GET /files/content`, `GET /files/history`, `GET /download` (zip).
  - Versions: `GET`/`POST /versions`, `GET /versions/{n}/download`, `POST /versions/{n}/restore?confirm=true`.
  - Changes: `POST /modify`, `GET /changes`, `POST /changes/{id}/apply?approve=true`, `POST /files/regenerate`.

### Verification
- `pytest`: **117 passed**.
- **Test case 2 ("Add user authentication to my existing project")**:
  - The plan prompt included the project's memory and the relevant code.
  - The migration only adds things: `CREATE TABLE users` and `ALTER TABLE tasks ADD COLUMN owner_id`.
  - Only the planned files changed.
  - The generated app, started in a subprocess, still serves the original tasks API, and register, login and wrong-password rejection work.
- Also covered: checkpoints created during a workflow, restore and its undo, plan repair (editing models, modifying a file that doesn't exist), the approval step for high-risk changes, rejection of destructive migrations, and the version and download endpoints.
---

## Phase 3 – Orchestration (complete)

### Delivered
- **`orchestration/workflow_manager.py`**: the workflow is a graph of 15 agent steps, from Project Manager through to Deployment. Optional steps (Code Review, Performance) don't block the steps after them if they fail. The workflow's state is stored in the `tasks` table, marked as `workflow` tasks, so it survives restarts.
- **`orchestration/task_scheduler.py`**: pure scheduling logic. It decides which steps are ready, blocks every step downstream of a failure, runs the steps with the most work waiting on them first, and calculates progress.
- **`orchestration/orchestrator.py`**:
  - Runs ready steps in parallel using asyncio, up to `max_parallel_agents` at once.
  - Supports all six task states and keeps a complete history: execution records, events and task attempts.
  - Retries a failed step up to its limit (2 by default), then blocks the steps that depend on it while independent branches keep going.
  - Human approval: it can pause for answers to the Project Manager's clarifying questions, and for architecture approval. Answers and rejection feedback are saved to project memory and passed to every later agent.
  - Pause lets running agents finish and starts no new ones. Resume retries failed and blocked steps without redoing completed work.
  - A run interrupted by a crash or restart becomes `paused`, with an event explaining why.
  - Other agents can hook into every step (used by the Supervisor and Memory agents in Phase 6), and individual steps can have custom handlers (used by the self-healing test loop in Phase 5).
  - At the end it writes `documentation/DEVFORGE_REPORT.md`, built only from recorded facts.
- **API**: `POST /start` (options: `wait_for_clarifications`, `approve_architecture`, `restart`, `max_parallel`), `/pause`, `/resume`, `GET /workflow`, `POST /approvals/{task_id}`, and `GET /tasks?kind=plan|workflow`.
- **New Project page**: the Generate Application button creates the project and starts the workflow, with checkboxes for the two approval steps.

### Verification
- `pytest`: **110 passed**. The 14 new tests cover:
  - All seven real core agents running under the orchestrator through to the final report.
  - Steps really running in parallel, and dependency order enforced.
  - A retry that succeeds, a step that hits its retry limit, downstream steps blocked, and an independent branch finishing anyway.
  - Resume redoing only failed work, pause then resume, and the clarification step (answers reach the Research agent's prompt).
  - Architecture rejection followed by a rerun with the feedback.
  - Honest failure for agents that aren't implemented, double-start rejection, restart recovery, and the API endpoints.
---

## Phase 2 – Core agents (complete)

### Delivered
- **`agents/base_agent.py`**: the shared lifecycle every agent uses.
  - Loads upstream outputs from persistent memory and fails fast with `missing_dependency` if any are absent.
  - Writes an `AgentExecution` record and emits `agent.started`, `agent.repairing`, `agent.completed` and `agent.failed` events.
  - Stores the validated output in project memory.
  - `ask_structured()` combines Pydantic validation with each agent's semantic checks. If a check fails, it sends the model a repair request listing the concrete problems, up to two rounds.
- **`agents/contracts.py`**: typed input/output contracts for all seven agents.
- **The seven agents**, each in its own file with its own prompts and checks:
  - **Project Manager**: functional and non-functional requirements, clarification questions with default assumptions, tasks assigned only to real agent ids, dependency-cycle detection and milestones. Tasks are saved to the `tasks` table, and re-planning replaces pending tasks.
  - **Research**: retrieves excerpts from `knowledge_base/` and asks the model to cite them. Citations to excerpts that weren't retrieved are removed in code, and `verified` is true only when evidence exists. If the knowledge base has nothing relevant, the report says so. React-style frontends are rejected unless the user asked for one.
  - **System Architect**: modules, folder structure, API contract, entities and dependencies. Checks cover `/api/` paths, unique endpoints, module references, safe paths and required files.
  - **UI/UX Designer**: pages, navigation, palette, typography, components and breakpoints. Checks cover navigation targets, page API calls against the contract, and WCAG contrast (text ≥ 4.5:1, muted ≥ 3:1).
  - **Database Engineer**:
    - The model designs the schema; checks cover primary keys, foreign-key targets and types, entity coverage and password-hash naming.
    - SQLAlchemy models are rendered from the validated design rather than written by the model.
    - The models are imported in an isolated subprocess, and migrations for SQLite and PostgreSQL are compiled by SQLAlchemy.
    - Example queries are checked with `EXPLAIN` while ATTACH and PRAGMA are blocked; invalid ones are dropped and reported.
  - **Frontend Developer**:
    - Builds one HTML page and one script per UI page, plus shared CSS, `api.js` and `app.js`. Plain HTML, CSS and JavaScript only.
    - Checks: HTML structure, `node --check` on JavaScript, CSS braces, local links resolve, no external scripts, viewport meta present, palette custom properties defined, every `/api/...` call exists in the contract, and no React, Vue, Angular, Svelte or Next.js.
  - **Backend Developer**:
    - Builds config, schemas, security (only when an endpoint needs auth), one router per module, and `main.py`. It reuses the generated models.
    - Checks: Python syntax, allowed packages only, and every name imported from a local module must actually exist there.
    - Compares declared routes with the API contract. A router missing endpoints gets one targeted regeneration, and anything still missing is reported in `endpoint_coverage`.
    - Writes `requirements.txt` from the imports actually used.
- **Pulled forward from Phase 4**: `services/file_manager.py` and `services/code_generator.py`.
  - File manager: path validation, versioned writes in `generated_files`, backups in `.devforge/backups/`, overwrite protection, deletion only with approval, and zip export.
  - Code generator: plans files, generates them in dependency order (independent files run in parallel), validates each one, repairs it once, then writes it. Files that are still invalid are written but flagged, never reported as good.
- **Pulled forward from Phase 6**: `rag/` with a document loader (front-matter metadata), a heading-aware chunker and a BM25 retriever behind a `Retriever` interface. Seven starter documents, written for this project, are in `knowledge_base/core/`.
- **API**:
  - `GET /api/projects/{id}/agents`: per-agent status, readiness and last error, built from real execution records.
  - `POST /api/projects/{id}/agents/{agent}/run` (202, runs in the background, progress over WebSocket).
  - `GET /api/projects/{id}/agents/{agent}/output`.
- **CLI**: `scripts/run_core_agents.py "idea"` runs all seven agents in dependency order (UI/UX with Database, then Frontend with Backend, in parallel) and prints live events.

### Verification
- `pytest`: **96 passed**.
- The agent tests use the real `LLMService` with a scripted provider, so JSON parsing, schema validation, repairs and usage tracking all run their production code paths.
- **Full pipeline**: all seven agents complete; tasks, executions, usage and events are recorded; files are written and valid; endpoint coverage is 100%.
- **Generated app works**: the generated backend is imported in a subprocess and its API is exercised: create, update, list and delete tasks, and the frontend is served.
- **Repairs**: unknown agent ids and cycles, invalid architecture, low contrast, React imports, broken links, missing endpoints, made-up packages and imports, fabricated citations, an empty knowledge base, and the give-up path after repeated failures.
- **Without an API key**: a run started from the API emits `agent.failed` with "No API key configured" and is recorded as failed.
- Bugs found and fixed while testing: empty `__init__.py` files were flagged invalid; an empty retriever silently fell back to the default knowledge base; unclosed HTML tags were hidden by a closing parent tag; code fences with an intro line weren't stripped.

### Known limitations
- **Not yet run against a live LLM**: no API key was available while building. The first real run is the main remaining risk. Most likely problem: provider-specific JSON quirks, which the repair loop is designed to absorb.
- Generated code is checked statically and is not executed. The only exceptions are the Database agent's own rendered models, which are imported in a subprocess. Running generated code waits for the Phase 5 sandbox.
- The dashboard doesn't yet have buttons to run agents. Use the API (`/docs`) or the CLI. The live workspace comes in Phase 7.
- Clarification questions are stored with default assumptions, but nothing pauses yet to wait for answers. "Awaiting approval" arrives with the orchestrator in Phase 3.

### Next: Phase 3
Build the orchestrator: create the task graph from the Project Manager plan, schedule by dependencies with limited parallelism, support all six task states including Awaiting Approval, add pause and resume, keep execution history, and wire up the Generate Application button.

---

## Phase 1 – Foundation (complete)

### Delivered
- **Configuration**: `app/config/settings.py` uses pydantic-settings and `.env`. `llm_config.py` handles provider configs and pricing from a user-supplied file (prices are never hardcoded).
- **Database**: SQLAlchemy 2 with SQLite by default and PostgreSQL through `DATABASE_URL`. There are 13 models: users, projects, agents, agent executions, tasks, generated files, test results, debugging history, deployment history, project memory, activity logs, project versions, LLM usage and app settings. Timestamps are timezone-aware UTC on every backend. Data access goes through a repository layer.
- **LLM service**: one async service for Groq, OpenAI, Anthropic and Gemini using their official SDKs. It provides JSON mode and Pydantic validation with one repair round-trip, retries with backoff that honours `Retry-After`, timeouts, typed errors and real token usage written to `llm_usage`.
- **Event bus and WebSockets**: every event is saved to `activity_logs` and pushed to `/ws` and `/ws/{project_id}`. Slow consumers drop their oldest events instead of blocking producers.
- **Projects**: creating a project makes an isolated workspace with the folders `frontend/`, `backend/`, `database/`, `tests/`, `documentation/` and `deployment/`. The original request is stored in persistent project memory. Deleting a project requires `?confirm=true`.
- **Security**: a path validator blocks traversal, absolute paths, symlink escapes and reserved names. API keys saved in the UI are Fernet-encrypted and only ever returned masked.
- **Agent catalogue**: all 18 agents are seeded with `implemented=false`. Each later phase sets the flag as it delivers working code.
- **Dashboard** (HTML/CSS/vanilla JS): Dashboard, New Project and Settings pages show only real API data and live events. Pages for later phases appear in the sidebar but are disabled.
- **Tooling**: `.env.example`, `requirements.txt`, `.gitignore`, `scripts/setup.py`, README.

### Verification
- `pytest`: **65 passed**. The suite covers the API, LLM service (retries, error mapping, schema repair, adapter payloads for all four SDK shapes, real `openai.RateLimitError` mapping), path security, secret encryption, the event bus and WebSocket delivery.
- The server was booted with uvicorn and all three pages were loaded in headless Chromium: no console errors, and the create-project flow works end to end with a live activity feed.
- All four provider SDK clients build successfully.

### Known limitations and decisions
- **No live LLM call was made during development** because no API keys were available in the build environment. Adapters are tested against SDK-shaped fakes. Use **Settings → Test** to verify your key with one real call.
- The **Generate Application** button creates the project and its workspace. The agent pipeline that acts on it starts in Phases 2–3.
- `/start`, `/pause`, `/resume`, `/modify` and `/deploy` are not exposed yet. They arrive with the orchestrator (Phase 3) and the deployment agent (Phase 8) rather than as stubs.
- Schema migrations use `create_all` for now. Alembic will be introduced once the schema stabilises after Phase 4.
- `Dockerfile` and `docker-compose.yml` for the platform itself come in Phase 8. The code-execution sandbox comes in Phase 5, before any generated code is run.

### Next: Phase 2
Build a `BaseAgent` (prompt templates, Pydantic I/O contracts, LLM calls through the shared service, event emission, execution records) and the seven core agents, each in its own file.
