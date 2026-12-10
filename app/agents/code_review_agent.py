"""Code Review Agent.

Combines deterministic static analysis (syntax, unused imports, bare excepts, eval, shell
injection, SQL string formatting, mutable defaults, long functions, XSS-prone innerHTML,
accessibility, duplicated blocks, TODOs, hardcoded secrets) with an LLM review focused on
logical errors. LLM findings are only kept if they point at a real file and a real line.
"""
from __future__ import annotations

from pydantic import BaseModel

from app.agents.base_agent import AgentContext, BaseAgent
from app.agents.contracts import ArchitectureSpec, Finding, LLMFindings, ReviewReport
from app.orchestration.agent_registry import AGENTS_BY_ID
from app.utils.static_analysis import (collect_sources, duplicate_blocks, html_findings, js_findings, python_findings,
                                       relationship_names)

SYSTEM_PROMPT = """You are the Code Review agent of DevForge AI. Review code like a senior engineer:
find real logical errors, wrong status codes, missing validation, broken error handling, inconsistent
behaviour between frontend and backend, and violations of the stated requirements. Do not report
style nits. Every finding must cite an existing file and line number from the code shown."""

PROMPT = """Review this generated application for LOGICAL errors and correctness problems.

Requirements:
{request}

API contract:
{endpoints}

Static analysis already found (do not repeat these):
{static}

Code (line numbers prefixed):
{code}"""

WEIGHTS = {"critical": 20, "high": 10, "medium": 4, "low": 1, "info": 0}
MAX_REVIEW_CHARS = 45_000


def number_lines(src: str) -> str:
    return "\n".join(f"{i:4d}| {l}" for i, l in enumerate(src.splitlines(), 1))


def score(findings: list[Finding]) -> int:
    return max(0, 100 - sum(WEIGHTS[f.severity] for f in findings))


class CodeReviewAgent(BaseAgent[ReviewReport]):
    agent_id = "code_review"
    name = "Code Reviewer"
    description = AGENTS_BY_ID["code_review"].description
    output_model = ReviewReport
    depends_on = ("architecture", "integration")
    dependency_models = {"architecture": ArchitectureSpec}
    system_prompt = SYSTEM_PROMPT

    def static_review(self, sources: dict[str, str]) -> list[Finding]:
        rels = relationship_names(sources.get("backend/app/models.py", ""))
        out: list[Finding] = []
        for path, src in sources.items():
            if path.endswith(".py"):
                out += python_findings(path, src, relationships=rels)
            elif path.endswith(".js"):
                out += js_findings(path, src)
            elif path.endswith(".html"):
                out += html_findings(path, src)
        return out + duplicate_blocks({p: s for p, s in sources.items() if not p.startswith("tests/")})

    async def execute(self, ctx: AgentContext, deps: dict[str, BaseModel]) -> ReviewReport:
        arch: ArchitectureSpec = deps["architecture"]  # type: ignore[assignment]
        sources = collect_sources(ctx.files, prefixes=("backend/", "frontend/"))
        static = self.static_review(sources)

        # Review the most important application files first, within a size budget.
        order = sorted(sources, key=lambda p: (not p.startswith("backend/app/routers/"), not p.endswith("main.py"),
                                               not p.startswith("frontend/js/"), p))
        chunks, size = [], 0
        for p in order:
            block = f"=== {p} ===\n{number_lines(sources[p])}\n"
            if p.endswith(".css") or size + len(block) > MAX_REVIEW_CHARS:
                continue
            chunks.append(block)
            size += len(block)
        lengths = {p: len(s.splitlines()) for p, s in sources.items()}

        def check(r: LLMFindings) -> list[str]:
            issues = []
            for f in r.findings:
                if f.file not in lengths:
                    issues.append(f"Finding refers to unknown file {f.file!r}")
                elif f.line is not None and not (1 <= f.line <= lengths[f.file]):
                    issues.append(f"{f.file} has {lengths[f.file]} lines; line {f.line} does not exist")
            return issues

        llm = await self.ask_structured(ctx, PROMPT.format(
            request=ctx.request_text(),
            endpoints="\n".join(f"- {e.key}: {e.summary}" for e in arch.api_endpoints),
            static="\n".join(f"- {f.file}:{f.line} {f.message}" for f in static[:60]) or "- nothing",
            code="\n".join(chunks)), LLMFindings, check=check, max_tokens=6000)
        for f in llm.findings:
            f.source = "llm"
        findings = sorted(static + llm.findings, key=lambda f: (list(WEIGHTS).index(f.severity), f.file, f.line or 0))
        return ReviewReport(findings=findings, summary=llm.summary, files_reviewed=len(sources), score=score(findings))

    def summarize(self, result: ReviewReport) -> str:
        serious = sum(f.severity in ("critical", "high") for f in result.findings)
        return (f"Code review: {len(result.findings)} findings ({serious} critical/high) across "
                f"{result.files_reviewed} files; quality score {result.score}/100.")
