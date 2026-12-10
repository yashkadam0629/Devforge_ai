"""Final project report, built only from recorded facts (executions, files, tests, usage)."""
from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy import func, select

from app.database.database import session_scope
from app.database.models import AgentExecution, GeneratedFile, Project, TestResult
from app.database.repositories import LLMUsageRepository, MemoryRepository
from app.orchestration.agent_registry import AGENTS_BY_ID
from app.orchestration.workflow_manager import workflow_tasks
from app.services.file_manager import FileManager

REPORT_PATH = "documentation/DEVFORGE_REPORT.md"


def build_report(project_id: str) -> str:
    with session_scope() as db:
        p = db.get(Project, project_id)
        tasks = workflow_tasks(db, project_id)
        durations = dict(db.execute(select(AgentExecution.agent_id, func.sum(AgentExecution.duration_ms))
                                    .where(AgentExecution.project_id == project_id)
                                    .group_by(AgentExecution.agent_id)).all())
        files = db.scalar(select(func.count(func.distinct(GeneratedFile.path))).where(
            GeneratedFile.project_id == project_id, GeneratedFile.is_deleted.is_(False)))
        last_run = db.scalar(select(TestResult.run_id).where(TestResult.project_id == project_id)
                             .order_by(TestResult.created_at.desc()))
        tests = {}
        if last_run:
            tests = dict(db.execute(select(TestResult.outcome, func.count()).where(TestResult.run_id == last_run)
                                    .group_by(TestResult.outcome)).all())
        usage = LLMUsageRepository(db).summary(project_id)
        clar = MemoryRepository(db).get_namespace(project_id, "requirements")
        lines = [f"# DevForge AI report — {p.name}", "",
                 f"Generated {datetime.now(timezone.utc):%Y-%m-%d %H:%M UTC}. Status: **{p.status.value}**, "
                 f"progress {p.progress:.0f}%.", "", "## Agents", "", "| Agent | Status | Attempts | Time | Notes |",
                 "|---|---|---|---|---|"]
        for t in tasks:
            note = (t.error or (t.result or {}).get("summary") or "").replace("|", "/").replace("\n", " ")[:160]
            ms = durations.get(t.agent_id)
            lines.append(f"| {AGENTS_BY_ID[t.agent_id].name} | {t.status.value} | {t.attempts} | "
                         f"{f'{ms / 1000:.1f}s' if ms else '-'} | {note} |")
        lines += ["", "## Output", "", f"- Files generated: {files}",
                  f"- Latest test run: " + (", ".join(f"{k} {v}" for k, v in sorted(tests.items())) if tests else "no tests run"),
                  f"- LLM calls: {usage['calls']} ({usage['input_tokens']} input / {usage['output_tokens']} output tokens)"
                  + (f", estimated cost ${usage['estimated_cost_usd']}" if usage["estimated_cost_usd"] is not None
                     else ", cost not estimated (no pricing configured)")]
        if clar.get("assumptions"):
            lines += ["", "## Assumptions", ""] + [f"- {a}" for a in clar["assumptions"]]
        if clar.get("clarification_answers"):
            lines += ["", "## Clarifications", ""] + [f"- **{q['question']}** {q['answer']}" for q in clar["clarification_answers"]]
        failed = [t for t in tasks if t.status.value in ("failed", "blocked")]
        if failed:
            lines += ["", "## Unresolved", ""] + [f"- {AGENTS_BY_ID[t.agent_id].name}: {t.error}" for t in failed]
        return "\n".join(lines) + "\n"


def write_final_report(project_id: str) -> str:
    report = build_report(project_id)
    with session_scope() as db:
        p = db.get(Project, project_id)
        fm = FileManager(p.id, p.workspace_path)
    fm.write(REPORT_PATH, report, agent_id=None, overwrite=True, summary="Final workflow report")
    return REPORT_PATH
