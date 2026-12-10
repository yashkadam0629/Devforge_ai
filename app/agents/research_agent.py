"""Research Agent.

Retrieves relevant excerpts from the approved local knowledge base, then asks the model
for technology recommendations, external APIs, libraries, challenges and feasibility.

Honesty rules enforced in code (not just in the prompt):
- citations must reference excerpts that were actually retrieved; anything else is removed
- a recommendation is `verified` only if at least one valid citation remains
- if nothing relevant was retrieved, the report says so explicitly
"""
from __future__ import annotations

from functools import lru_cache

from pydantic import BaseModel

from app.agents.base_agent import AgentContext, BaseAgent
from app.agents.contracts import RequirementsSpec, ResearchReport, SourceRef
from app.config.settings import get_settings
from app.orchestration.agent_registry import AGENTS_BY_ID
from app.rag.retriever import BM25Retriever, RetrievedChunk, Retriever
from app.utils.validators import mentions_js_framework

SYSTEM_PROMPT = """You are the Research agent of DevForge AI. You recommend technologies for a project
using ONLY the provided knowledge-base excerpts as evidence. Cite excerpt ids (like S2) that directly
support a recommendation. If no excerpt supports a point, leave citations empty — never invent
documentation, URLs, versions or benchmarks, and never claim to have verified something you were not shown.
Defaults unless the user explicitly asked otherwise: Python + FastAPI backend, SQLAlchemy ORM,
plain HTML/CSS/vanilla JavaScript frontend (never React, Vue, Angular, Svelte or Next.js)."""

PROMPT = """Project request:
{request}

Requirements summary: {summary}
Application type: {app_type}
Functional requirements:
{frs}
Non-functional requirements:
{nfrs}

Knowledge-base excerpts (cite by id):
{excerpts}

Produce recommendations covering at least: backend_framework, database, frontend, authentication
(if users log in), testing and deployment. List external APIs the features need (mark requires_credentials
and paid honestly), Python libraries, the main technical challenges with mitigations, and an overall
feasibility rating."""

def default_retriever() -> Retriever:
    """Hybrid (vector + BM25) retrieval over the approved knowledge base."""
    try:
        from app.rag.rag_engine import get_rag_engine

        return get_rag_engine()
    except Exception:  # pragma: no cover - fall back to lexical search if the index cannot be built
        return _bm25_fallback()


@lru_cache(maxsize=1)
def _bm25_fallback() -> BM25Retriever:
    return BM25Retriever.from_directory(get_settings().knowledge_base_dir)


def research_queries(spec: RequirementsSpec) -> list[str]:
    qs = [f"{spec.app_type} {spec.summary}"]
    qs += [f"{r.title} {r.description}" for r in spec.functional_requirements[:12]]
    qs += [f"{r.title} {r.description}" for r in spec.non_functional_requirements[:6]]
    qs += ["fastapi backend project structure", "sqlalchemy models relationships", "sqlite postgresql choice",
           "vanilla javascript fetch api frontend responsive", "authentication password hashing token",
           "pytest api testing", "docker deployment"]
    return qs


def gather_sources(retriever: Retriever, queries: list[str], *, per_query: int = 3,
                   limit: int = 12) -> list[RetrievedChunk]:
    best: dict[str, RetrievedChunk] = {}
    for q in queries:
        for hit in retriever.search(q, top_k=per_query, min_score=0.5):
            if hit.id not in best or hit.score > best[hit.id].score:
                best[hit.id] = hit
    return sorted(best.values(), key=lambda h: h.score, reverse=True)[:limit]


class ResearchAgent(BaseAgent[ResearchReport]):
    agent_id = "research"
    name = "Research"
    description = AGENTS_BY_ID["research"].description
    output_model = ResearchReport
    depends_on = ("project_manager",)
    dependency_models = {"project_manager": RequirementsSpec}
    system_prompt = SYSTEM_PROMPT

    def __init__(self, retriever: Retriever | None = None):
        self.retriever = retriever

    async def execute(self, ctx: AgentContext, deps: dict[str, BaseModel]) -> ResearchReport:
        spec: RequirementsSpec = deps["project_manager"]  # type: ignore[assignment]
        retriever = self.retriever if self.retriever is not None else default_retriever()
        hits = gather_sources(retriever, research_queries(spec))
        labelled = {f"S{i + 1}": h for i, h in enumerate(hits)}
        excerpts = "\n\n".join(
            f"[{sid}] {h.metadata.get('title', '')} — {h.metadata.get('section', '')} (source: {h.metadata.get('source', '')})\n{h.text[:1100]}"
            for sid, h in labelled.items()) or "(no relevant excerpts found in the knowledge base)"

        allow_framework = ctx.original_request.get("frontend", "html-css-vanilla-js") != "html-css-vanilla-js"

        def check(r: ResearchReport) -> list[str]:
            issues = []
            if not allow_framework:
                for rec in r.recommendations:
                    if rec.category == "frontend" and mentions_js_framework(rec.choice):
                        issues.append(f"Frontend recommendation {rec.choice!r} uses a JS framework; the user requires "
                                      "plain HTML, CSS and vanilla JavaScript.")
            if not any(rec.category == "backend_framework" for rec in r.recommendations):
                issues.append("Missing a backend_framework recommendation")
            return issues

        prompt = PROMPT.format(
            request=ctx.request_text(), summary=spec.summary, app_type=spec.app_type,
            frs="\n".join(f"- {r.id} {r.title}: {r.description}" for r in spec.functional_requirements),
            nfrs="\n".join(f"- {r.id} {r.title}: {r.description}" for r in spec.non_functional_requirements) or "- none",
            excerpts=excerpts)
        report = await self.ask_structured(ctx, prompt, ResearchReport, check=check, max_tokens=6000)
        return self.ground(report, labelled)

    @staticmethod
    def ground(report: ResearchReport, labelled: dict[str, RetrievedChunk]) -> ResearchReport:
        """Strip citations that point to excerpts we did not retrieve; set `verified` from evidence."""
        removed = 0
        for rec in report.recommendations:
            valid = [c for c in rec.citations if c in labelled]
            removed += len(rec.citations) - len(valid)
            rec.citations = valid
            rec.verified = bool(valid)
        report.sources = [SourceRef(id=sid, source=h.metadata.get("source", ""), title=h.metadata.get("title", ""),
                                    score=h.score) for sid, h in labelled.items()]
        notes = []
        if not labelled:
            notes.append("No relevant knowledge-base documents were found; all recommendations are based on "
                         "the model's general knowledge and are unverified.")
        if removed:
            notes.append(f"{removed} citation(s) referenced excerpts that were not retrieved and were removed.")
        unverified = [r.choice for r in report.recommendations if not r.verified]
        if unverified and labelled:
            notes.append("Not supported by the knowledge base (model knowledge only): " + ", ".join(unverified))
        report.unverified_note = " ".join(notes) or None
        return report

    def summarize(self, result: ResearchReport) -> str:
        verified = sum(r.verified for r in result.recommendations)
        return (f"Research completed: {len(result.recommendations)} recommendations "
                f"({verified} backed by knowledge-base sources), feasibility {result.feasibility.rating}.")
