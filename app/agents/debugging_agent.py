"""Debugging Agent.

For each real failing test from the latest Testing report:
 1. capture the failure and its stack trace
 2. collect the files the traceback points to (plus the failing test and relevant routers)
 3. ask for a root-cause diagnosis naming ONE target file (validated: file exists, is source code,
    is not schema-generated; a test may only be "fixed" if the diagnosis says the test is wrong)
 4. the owning development agent (Backend / Frontend / Testing prompt) writes the corrected file
 5. the correction is applied in an ISOLATED copy of the workspace and the failing test is run
 6. if it passes, the full regression suite is run in the same isolated copy
 7. the fix is committed to the real workspace only if no previously passing test now fails
Each failure signature has a retry limit (settings.max_debug_retries); the identical correction
is never tried twice; every attempt is stored in `debug_history`; failures that exhaust their
attempts are reported as unresolved (escalated), never ignored.
"""
from __future__ import annotations

import ast
import hashlib
import re

from pydantic import BaseModel

from app.agents.backend_agent import SYSTEM_PROMPT as BACKEND_SYSTEM
from app.agents.base_agent import AgentContext, BaseAgent
from app.agents.contracts import DebugAttempt, DebugDiagnosis, DebugReport, TestReport
from app.agents.frontend_agent import SYSTEM_PROMPT as FRONTEND_SYSTEM
from app.agents.testing_agent import SYSTEM_PROMPT as TESTING_SYSTEM
from app.config.settings import get_settings
from app.database.database import session_scope
from app.database.models import DebugHistory
from app.orchestration.agent_registry import AGENTS_BY_ID
from app.services import execution_service
from app.utils.validators import strip_code_fences, validate_file

SYSTEM_PROMPT = """You are the Debugging agent of DevForge AI. You find the ROOT CAUSE of a failing test from
its stack trace and the code, and name exactly one file whose change fixes it. Prefer fixing application
code. Only say the test is wrong if the application behaviour matches the requirements and API contract
and the test's expectation contradicts them."""

DIAG_PROMPT = """A test is failing.

Test: {test}
Failure output (stack trace):
{message}

Requirements:
{request}

API contract:
{endpoints}

Files involved:
{files}

{history}Diagnose the root cause and choose the single file to change. Allowed target files:
{allowed}"""

FIX_PROMPT = """Fix {path}.

Failing test: {test}
Failure output:
{message}

Root cause: {root_cause}
Fix instructions: {instructions}

{context}
Current contents of {path}:
{content}

Return ONLY the complete corrected {path}. Change only what is needed for this fix; keep all other behaviour."""

TRACE_FILE = re.compile(r'File "([^"]+)", line (\d+)|^([\w/.\-]+\.py):(\d+)', re.M)
GENERATED_ONLY = {"backend/app/models.py", "backend/app/database.py", "tests/conftest.py"}
NS = "debugging"


def signature(test: str, message: str) -> str:
    first = next((l for l in message.splitlines() if l.strip()), "")
    first = re.sub(r"0x[0-9a-f]+|\d+", "N", first)[:200]
    return hashlib.sha1(f"{test}|{first}".encode()).hexdigest()[:16]


def traceback_files(message: str, known: set[str]) -> list[str]:
    found = []
    for m in TRACE_FILE.finditer(message):
        raw = (m.group(1) or m.group(3) or "").replace("\\", "/")
        for k in known:
            if raw.endswith(k) and k not in found:
                found.append(k)
    return found


def owner_of(path: str) -> tuple[str, str]:
    if path.startswith("frontend/"):
        return "frontend", FRONTEND_SYSTEM
    if path.startswith("tests/"):
        return "testing", TESTING_SYSTEM
    return "backend", BACKEND_SYSTEM


def test_strength(content: str) -> tuple[int, int]:
    try:
        tree = ast.parse(content)
    except SyntaxError:
        return 0, 0
    tests = sum(isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name.startswith("test_") for n in ast.walk(tree))
    asserts = sum(isinstance(n, ast.Assert) for n in ast.walk(tree))
    return tests, asserts


class DebuggingAgent(BaseAgent[DebugReport]):
    agent_id = "debugging"
    name = "Debugging"
    description = AGENTS_BY_ID["debugging"].description
    output_model = DebugReport
    depends_on = ("testing",)
    dependency_models = {"testing": TestReport}
    system_prompt = SYSTEM_PROMPT
    max_failures_per_round = 5

    async def execute(self, ctx: AgentContext, deps: dict[str, BaseModel]) -> DebugReport:
        report: TestReport = deps["testing"]  # type: ignore[assignment]
        state = self._state(ctx)
        max_retries = get_settings().max_debug_retries
        out = DebugReport()
        baseline_failing = {f.test for f in report.failures}
        known = set(ctx.files.list_files())
        arch = ctx.get_output("architecture") or {}
        endpoints = "\n".join(f"- {e['method']} {e['path']}: {e['summary']}" for e in arch.get("api_endpoints", []))

        seen_sigs = set()
        for failure in report.failures[: self.max_failures_per_round]:
            sig = signature(failure.test, failure.message)
            if sig in seen_sigs:
                continue
            seen_sigs.add(sig)
            entry = state.setdefault(sig, {"attempts": 0, "patches": [], "test": failure.test})
            if entry["attempts"] >= max_retries:
                out.unresolved.append(failure.test)
                out.attempts.append(DebugAttempt(signature=sig, test=failure.test, attempt=entry["attempts"],
                                                 root_cause="", target_file="", outcome="escalated",
                                                 detail=f"Retry limit ({max_retries}) reached"))
                continue
            entry["attempts"] += 1
            attempt = await self._attempt(ctx, failure, sig, entry, known, endpoints, baseline_failing)
            out.attempts.append(attempt)
            self._record(ctx, attempt)
            if attempt.outcome == "fixed":
                out.fixed.append(failure.test)
                baseline_failing.discard(failure.test)
            else:
                if entry["attempts"] >= max_retries:
                    out.unresolved.append(failure.test)
            ctx.remember(NS, "signatures", state)
        ctx.remember(NS, "signatures", state)
        return out

    async def _attempt(self, ctx, failure, sig, entry, known, endpoints, baseline_failing) -> DebugAttempt:
        await ctx.events.emit("debug.started", f"Debugging Agent is investigating {failure.test} "
                              f"(attempt {entry['attempts']}).", project_id=ctx.project_id, agent_id=self.agent_id)
        test_file = failure.test.split("::")[0]
        involved = traceback_files(failure.message, known)
        if test_file in known and test_file not in involved:
            involved.append(test_file)
        for rel in sorted(known):
            if rel.startswith("backend/app/routers/") and rel not in involved and len(involved) < 6:
                involved.append(rel)
        allowed = sorted(p for p in known if p.endswith((".py", ".js", ".html")) and p not in GENERATED_ONLY
                         and p.startswith(("backend/app/", "frontend/", "tests/")))
        history = ""
        if entry["patches"]:
            history = (f"Previous fixes for this failure were tried {len(entry['patches'])} time(s) and did not work; "
                       "find a different root cause.\n\n")

        def check(d: DebugDiagnosis) -> list[str]:
            issues = []
            if d.target_file not in allowed:
                issues.append(f"target_file {d.target_file!r} is not one of the allowed files")
            if d.target_file.startswith("tests/") and not d.test_is_wrong:
                issues.append("target_file is a test but test_is_wrong is false; fix the application instead")
            return issues

        files_txt = "\n\n".join(f"--- {p} ---\n{ctx.files.read(p)[:7000]}" for p in involved)
        try:
            diag = await self.ask_structured(ctx, DIAG_PROMPT.format(
                test=failure.test, message=failure.message[:5000], request=ctx.request_text(), endpoints=endpoints,
                files=files_txt, history=history, allowed="\n".join(f"- {p}" for p in allowed)), DebugDiagnosis, check=check)
        except Exception as exc:  # diagnosis impossible -> report, do not crash the loop
            return DebugAttempt(signature=sig, test=failure.test, attempt=entry["attempts"], root_cause="",
                                target_file="", outcome="failed", detail=f"Diagnosis failed: {getattr(exc, 'message', exc)}")

        owner, system = owner_of(diag.target_file)
        current = ctx.files.read(diag.target_file)
        context = "\n\n".join(f"--- {p} ---\n{ctx.files.read(p)[:5000]}" for p in involved if p != diag.target_file)
        fixed = strip_code_fences(await self.ask_text(ctx, FIX_PROMPT.format(
            path=diag.target_file, test=failure.test, message=failure.message[:4000], root_cause=diag.root_cause,
            instructions=diag.fix_instructions, context=context[:20000], content=current),
            system=system, max_tokens=8000, temperature=0.1))

        def result(outcome: str, detail: str) -> DebugAttempt:
            return DebugAttempt(signature=sig, test=failure.test, attempt=entry["attempts"], root_cause=diag.root_cause,
                                target_file=diag.target_file, outcome=outcome, detail=detail)

        problems = validate_file(diag.target_file, fixed)
        if problems:
            return result("failed", f"Correction is invalid: {problems}")
        if diag.target_file.startswith("tests/"):
            (t0, a0), (t1, a1) = test_strength(current), test_strength(fixed)
            if t1 < t0 or a1 < a0 - 1:
                return result("failed", f"Rejected: the correction weakens the tests ({t0}→{t1} tests, {a0}→{a1} asserts)")
        patch = hashlib.sha1(fixed.encode()).hexdigest()
        if patch in entry["patches"]:
            return result("failed", "Rejected: this exact correction was already tried")
        entry["patches"].append(patch)
        if fixed == current:
            return result("failed", "The proposed correction does not change the file")

        overrides = {diag.target_file: fixed}
        single = execution_service.run_pytest(ctx.project_id, targets=[failure.test], overrides=overrides, record=False)
        if single.failures or not single.cases:
            msg = single.failures[0].message.splitlines()[0][:300] if single.failures else "test did not run"
            return result("failed", f"Failing test still fails in the isolated workspace: {msg}")
        regression = execution_service.run_pytest(ctx.project_id, overrides=overrides, record=False)
        newly_broken = sorted({t.nodeid for t in regression.failures} - baseline_failing)
        if newly_broken:
            return result("failed", f"Rejected: fix breaks previously passing tests {newly_broken[:5]}")
        ctx.files.write(diag.target_file, fixed, agent_id=owner, overwrite=True,
                        summary=f"Debugging fix for {failure.test}: {diag.root_cause[:200]}")
        await ctx.events.emit("debug.fixed", f"Debugging Agent fixed {failure.test} by correcting {diag.target_file} "
                              f"({owner} agent); regression suite passed.", project_id=ctx.project_id, agent_id=self.agent_id)
        return result("fixed", f"Verified in isolation: {regression.counts['passed']}/{regression.counts['total']} tests pass")

    def _state(self, ctx: AgentContext) -> dict:
        from app.database.repositories import MemoryRepository

        with session_scope() as db:
            return dict(MemoryRepository(db).get_namespace(ctx.project_id, NS).get("signatures") or {})

    @staticmethod
    def _record(ctx: AgentContext, a: DebugAttempt) -> None:
        with session_scope() as db:
            db.add(DebugHistory(project_id=ctx.project_id, attempt=a.attempt, error_signature=a.signature,
                                root_cause=(a.root_cause or a.detail)[:4000], patch=a.target_file or None,
                                outcome=a.outcome))

    def summarize(self, result: DebugReport) -> str:
        return (f"Debugging: {len(result.fixed)} failure(s) fixed and verified, "
                f"{len(result.unresolved)} unresolved, {len(result.attempts)} attempt(s).")
