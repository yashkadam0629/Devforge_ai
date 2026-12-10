"""Dependency Agent.

- identifies required libraries from the imports actually used in backend/ and tests/
- maps imports to PyPI distributions using the execution environment's own metadata
  (importlib.metadata.packages_distributions), falling back to known names and — for imports
  it cannot resolve — the model (validated as plausible distribution names)
- detects packages missing from requirements.txt, unused requirements, packages that are not
  installed in the execution environment (they would fail with ModuleNotFoundError), and version
  conflicts (requirement specifiers and installed packages' own Requires-Dist, like `pip check`)
- writes a pinned requirements.txt (exact versions that were tested) and requirements-dev.txt
"""
from __future__ import annotations

import importlib.metadata as md
import re

from packaging.markers import default_environment
from packaging.requirements import InvalidRequirement, Requirement
from packaging.utils import canonicalize_name
from pydantic import BaseModel

from app.agents.backend_agent import PACKAGE_MAP, indirect_requirements
from app.agents.base_agent import AgentContext, BaseAgent
from app.agents.contracts import DependencyReport, PackageMapping
from app.orchestration.agent_registry import AGENTS_BY_ID
from app.services.code_generator import CodeGenerator
from app.utils.validators import third_party_imports

SYSTEM_PROMPT = """You are the Dependency agent of DevForge AI. Map Python import names to the exact PyPI
distribution names that provide them (e.g. jose -> python-jose, jwt -> PyJWT, yaml -> PyYAML). If you
are not sure, omit the import rather than guessing."""

ALWAYS_KEEP = {"uvicorn", "fastapi", "sqlalchemy", "pydantic"}  # the server + core stack
DEV_PACKAGES = ["pytest", "httpx", "pytest-cov"]
DIST_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._\-]*(\[[A-Za-z0-9,_\-]+\])?$")


def installed_version(dist: str) -> str | None:
    try:
        return md.version(re.sub(r"\[.*\]", "", dist))
    except md.PackageNotFoundError:
        return None


def check_conflicts(requirements: list[str]) -> list[str]:
    env = default_environment()
    conflicts, seen = [], set()
    queue = list(requirements)
    while queue:
        line = queue.pop(0)
        try:
            req = Requirement(line)
        except InvalidRequirement:
            conflicts.append(f"Invalid requirement line: {line!r}")
            continue
        name = canonicalize_name(req.name)
        if name in seen:
            continue
        seen.add(name)
        version = installed_version(req.name)
        if version is None:
            continue
        if req.specifier and not req.specifier.contains(version, prereleases=True):
            conflicts.append(f"{req.name}: requirement '{req.specifier}' but {version} is installed")
        for dep in md.requires(req.name) or []:
            try:
                d = Requirement(dep)
            except InvalidRequirement:
                continue
            extras = req.extras or {""}
            if d.marker and not any(d.marker.evaluate({**env, "extra": e}) for e in extras):
                continue
            dv = installed_version(d.name)
            if dv is None:
                if not d.marker:
                    conflicts.append(f"{req.name} {version} requires {d}, which is not installed")
                continue
            if d.specifier and not d.specifier.contains(dv, prereleases=True):
                conflicts.append(f"{req.name} {version} requires {d}, but {d.name} {dv} is installed")
    return conflicts


class DependencyAgent(BaseAgent[DependencyReport]):
    agent_id = "dependency"
    name = "Dependency"
    description = AGENTS_BY_ID["dependency"].description
    output_model = DependencyReport
    depends_on = ("backend",)
    system_prompt = SYSTEM_PROMPT

    async def execute(self, ctx: AgentContext, deps: dict[str, BaseModel]) -> DependencyReport:
        app_imports: set[str] = set()
        backend_sources = {}
        for rel in ctx.files.list_files():
            if rel.startswith("backend/") and rel.endswith(".py"):
                backend_sources[rel] = ctx.files.read(rel)
                app_imports |= third_party_imports(backend_sources[rel], {"app"})
        test_imports: set[str] = set()
        for rel in ctx.files.list_files():
            if rel.startswith("tests/") and rel.endswith(".py"):
                test_imports |= third_party_imports(ctx.files.read(rel), {"app", "tests"})

        env_map = md.packages_distributions()
        mapping: dict[str, str] = {}
        unknown = []
        for imp in sorted(app_imports | test_imports):
            if imp in PACKAGE_MAP:
                mapping[imp] = PACKAGE_MAP[imp]
            elif env_map.get(imp):
                mapping[imp] = env_map[imp][0]
            else:
                unknown.append(imp)
        if unknown:
            resolved = await self.ask_structured(
                ctx, f"Map these Python import names to PyPI distributions: {unknown}", PackageMapping,
                check=lambda m: [f"{k} -> {v!r} is not a valid distribution name" for k, v in m.mappings.items()
                                 if not DIST_NAME.match(v)])
            mapping.update({k: v for k, v in resolved.mappings.items() if k in unknown})

        def base(n: str) -> str:
            return canonicalize_name(re.sub(r"\[.*\]", "", n))

        needed = {mapping[i] for i in app_imports if i in mapping} | set(indirect_requirements(backend_sources))
        existing_lines = [l.split("#")[0].strip() for l in (ctx.files.read("requirements.txt").splitlines()
                                                             if ctx.files.exists("requirements.txt") else [])]
        existing = {}
        for l in existing_lines:
            if l:
                try:
                    existing[canonicalize_name(Requirement(l).name)] = l
                except InvalidRequirement:
                    pass
        missing = sorted(n for n in needed if base(n) not in existing)
        unused = sorted(l for k, l in existing.items()
                        if k not in {base(n) for n in needed} and k not in ALWAYS_KEEP)
        wanted = sorted({*existing.values(), *missing} - set(unused), key=str.lower)
        not_installed = sorted(r for r in wanted if installed_version(Requirement(r).name) is None)
        conflicts = check_conflicts(wanted)

        def pin(line: str) -> str:
            req = Requirement(line)
            v = installed_version(req.name)
            extras = f"[{','.join(sorted(req.extras))}]" if req.extras else ""
            return f"{req.name}{extras}=={v}" if v and not req.specifier else line

        pinned = [pin(r) for r in wanted]
        dev = [f"{p}=={installed_version(p)}" if installed_version(p) else p for p in DEV_PACKAGES]
        gen = CodeGenerator(ctx.files, agent_id=self.agent_id)
        gen.write_template("requirements.txt", "# Pinned by DevForge AI Dependency agent to the versions that were tested\n"
                           + "\n".join(pinned) + "\n", "Pinned runtime dependencies")
        gen.write_template("requirements-dev.txt", "-r requirements.txt\n" + "\n".join(dev) + "\n", "Test dependencies")
        for problem in not_installed:
            await ctx.events.emit("dependency.missing", f"{problem} is required but not installed in the execution "
                                  "environment; tests that import it will fail.", level="warning",
                                  project_id=ctx.project_id, agent_id=self.agent_id)
        return DependencyReport(requirements=pinned, dev_requirements=dev, imports=mapping,
                                missing_from_requirements=missing, unused_requirements=unused,
                                not_installed=not_installed, conflicts=conflicts,
                                ok=not not_installed and not conflicts)

    def summarize(self, result: DependencyReport) -> str:
        return (f"Dependencies: {len(result.requirements)} pinned; {len(result.missing_from_requirements)} added, "
                f"{len(result.unused_requirements)} unused, {len(result.not_installed)} not installed, "
                f"{len(result.conflicts)} conflict(s).")
