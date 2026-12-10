"""Code-generation engine used by the developer agents.

Flow per agent:  file plan (structured JSON)  →  one LLM call per file (raw source)
→ static validation  →  targeted repair with the concrete errors  →  write via FileManager.

Generating each file separately (instead of one giant JSON blob) keeps outputs within
token limits, avoids JSON-escaping of source code, and lets each file be validated and
repaired on its own. Files are generated in dependency order; files at the same level
run concurrently (bounded by a semaphore).

Phase 4 extends this module with regeneration and targeted modification of existing files.
"""
from __future__ import annotations

import asyncio
import difflib
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field

from app.agents.contracts import FileArtifact, PlannedFile
from app.services.file_manager import FileManager
from app.utils.validators import strip_code_fences, validate_file

logger = logging.getLogger(__name__)

GenerateFn = Callable[[str], Awaitable[str]]  # prompt -> raw model text
PromptFn = Callable[[PlannedFile, dict[str, str]], str]  # (file, already generated sources) -> prompt
CheckFn = Callable[[str, str, dict[str, str]], list[str]]  # (path, content, other sources) -> issues


@dataclass
class GenerationOutcome:
    artifacts: list[FileArtifact] = field(default_factory=list)
    sources: dict[str, str] = field(default_factory=dict)
    issues: list[str] = field(default_factory=list)


def dependency_levels(plan: list[PlannedFile]) -> list[list[PlannedFile]]:
    """Group files into levels so each file comes after the files it depends on.

    Unknown dependencies are ignored; cycles are broken by placing the remaining files last.
    """
    by_path = {f.path: f for f in plan}
    remaining = {f.path: {d for d in f.depends_on if d in by_path and d != f.path} for f in plan}
    levels: list[list[PlannedFile]] = []
    done: set[str] = set()
    while remaining:
        ready = [p for p, deps in remaining.items() if deps <= done]
        if not ready:  # cycle
            ready = list(remaining)
        levels.append([by_path[p] for p in sorted(ready)])
        done.update(ready)
        for p in ready:
            remaining.pop(p)
    return levels


class CodeGenerator:
    def __init__(self, files: FileManager, *, agent_id: str, max_repairs: int = 1, concurrency: int = 3,
                 on_file: Callable[[FileArtifact], Awaitable[None]] | None = None,
                 extra_check: CheckFn | None = None):
        self.files = files
        self.extra_check = extra_check
        self.agent_id = agent_id
        self.max_repairs = max_repairs
        self.sem = asyncio.Semaphore(concurrency)
        self.on_file = on_file

    async def generate(self, plan: list[PlannedFile], build_prompt: PromptFn, generate: GenerateFn,
                       *, overwrite: bool = True) -> GenerationOutcome:
        out = GenerationOutcome()
        for level in dependency_levels(plan):
            results = await asyncio.gather(
                *(self._one(f, build_prompt, generate, dict(out.sources), overwrite) for f in level))
            for path, source, artifact in results:
                out.sources[path] = source
                out.artifacts.append(artifact)
                out.issues += [f"{path}: {i}" for i in artifact.issues]
        return out

    async def _one(self, f: PlannedFile, build_prompt: PromptFn, generate: GenerateFn,
                   context_sources: dict[str, str], overwrite: bool) -> tuple[str, str, FileArtifact]:
        async with self.sem:
            prompt = build_prompt(f, context_sources)
            source = strip_code_fences(await generate(prompt))
            issues = self._check(f.path, source, context_sources)
            attempt = 0
            while issues and attempt < self.max_repairs:
                attempt += 1
                logger.info("Repairing %s (attempt %d): %s", f.path, attempt, issues)
                repair = (f"{prompt}\n\n---\nYour previous version of {f.path} had these problems:\n"
                          + "\n".join(f"- {i}" for i in issues)
                          + f"\n\nPrevious version:\n{source[:20000]}\n\nReturn the complete corrected file only.")
                source = strip_code_fences(await generate(repair))
                issues = self._check(f.path, source, context_sources)

            # Files that still fail validation are written anyway (so Debugging/Testing agents can
            # work on them later) but are clearly flagged invalid, never reported as good.
            written = self.files.write(f.path, source, agent_id=self.agent_id, overwrite=overwrite,
                                       summary=f.purpose[:500])
            artifact = FileArtifact(path=written.path, version=written.version, size_bytes=written.size_bytes,
                                    sha256=written.sha256, valid=not issues, issues=issues)
            if self.on_file:
                await self.on_file(artifact)
            return f.path, source, artifact

    async def modify(self, path: str, instructions: str, generate: GenerateFn, *, context: str = "",
                     create: bool = False) -> tuple[str, FileArtifact]:
        """Targeted modification of one existing file (or creation of a new one) with validation + repair.

        The model receives the current file and must return the complete updated file; the
        previous version is backed up by FileManager and the line diff is recorded.
        """
        exists = self.files.exists(path)
        if not exists and not create:
            raise FileNotFoundError(path)
        current = self.files.read(path) if exists else ""
        others: dict[str, str] = {}
        prompt = (f"{'Modify' if exists else 'Create'} the file {path}.\n\nChange request:\n{instructions}\n\n"
                  f"{context}\n\n"
                  + (f"Current contents of {path}:\n{current}\n\n" if exists else "")
                  + "Rules: keep every existing behaviour that the change request does not mention; keep the "
                    "file's style and conventions; return ONLY the complete updated file.")
        planned = PlannedFile(path=path, purpose=instructions[:500])
        async with self.sem:
            source = strip_code_fences(await generate(prompt))
            issues = self._check(path, source, others)
            attempt = 0
            while issues and attempt < self.max_repairs:
                attempt += 1
                source = strip_code_fences(await generate(
                    f"{prompt}\n\n---\nYour previous answer had these problems:\n" + "\n".join(f"- {i}" for i in issues)
                    + f"\n\nPrevious answer:\n{source[:20000]}\n\nReturn the complete corrected file only."))
                issues = self._check(path, source, others)
            diff = list(difflib.unified_diff(current.splitlines(), source.splitlines(), lineterm="", n=0))
            added = sum(1 for d in diff if d.startswith("+") and not d.startswith("+++"))
            removed = sum(1 for d in diff if d.startswith("-") and not d.startswith("---"))
            w = self.files.write(path, source, agent_id=self.agent_id, overwrite=True,
                                 summary=f"{planned.purpose[:300]} (+{added}/-{removed} lines)")
        artifact = FileArtifact(path=w.path, version=w.version, size_bytes=w.size_bytes, sha256=w.sha256,
                                valid=not issues, issues=issues)
        if self.on_file:
            await self.on_file(artifact)
        return source, artifact

    def _check(self, path: str, source: str, others: dict[str, str]) -> list[str]:
        issues = validate_file(path, source)
        if self.extra_check and not any(i.startswith(("SyntaxError", "JS ")) for i in issues):
            issues += self.extra_check(path, source, others)
        return issues

    def write_template(self, path: str, content: str, summary: str) -> FileArtifact:
        """Write deterministic (non-LLM) output, e.g. models rendered from a validated schema."""
        issues = validate_file(path, content)
        w = self.files.write(path, content, agent_id=self.agent_id, overwrite=True, summary=summary)
        return FileArtifact(path=w.path, version=w.version, size_bytes=w.size_bytes, sha256=w.sha256,
                            valid=not issues, issues=issues, generated_by="template")
