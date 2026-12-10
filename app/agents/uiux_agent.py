"""UI/UX Agent.

Plans the user experience: pages and layouts, navigation, colour palette, typography,
responsive strategy and reusable components. Produces the UI specification the
Frontend Developer agent implements. Checks are enforced in code: navigation targets
exist, every page's API calls exist in the architecture contract, and text colours
meet WCAG contrast ratios.
"""
from __future__ import annotations

from pydantic import BaseModel

from app.agents.base_agent import AgentContext, BaseAgent
from app.agents.contracts import ArchitectureSpec, RequirementsSpec, UISpec
from app.orchestration.agent_registry import AGENTS_BY_ID
from app.utils.validators import normalize_path

SYSTEM_PROMPT = """You are the UI/UX Designer agent of DevForge AI. You design clean, professional,
accessible and responsive interfaces that will be built with plain HTML, CSS and vanilla JavaScript
(no frameworks, no component libraries). Specify things precisely enough that a developer can build
them without guessing: page sections, components, states (loading, empty, error) and API usage."""

PROMPT = """Design the UI for this application.

{request}

Requirements:
{frs}
User roles: {roles}

Available API endpoints (pages may only use these, written exactly as "METHOD /path"):
{endpoints}

Rules:
- One page per main user flow; filename is a lowercase .html file name; include index.html.
- navigation items reference page ids.
- Colours are hex. Body text on background must have contrast ≥ 4.5:1; muted text ≥ 3:1.
- Components list their states (e.g. default, hover, loading, empty, error, disabled).
- Give breakpoints in px (e.g. mobile 0, tablet 768, desktop 1024)."""


def _luminance(hex_colour: str) -> float:
    h = hex_colour.lstrip("#")
    if len(h) == 3:
        h = "".join(c * 2 for c in h)
    channels = []
    for i in (0, 2, 4):
        c = int(h[i:i + 2], 16) / 255
        channels.append(c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4)
    r, g, b = channels
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def contrast_ratio(a: str, b: str) -> float:
    la, lb = sorted((_luminance(a), _luminance(b)), reverse=True)
    return round((la + 0.05) / (lb + 0.05), 2)


def endpoint_key(key: str) -> str:
    parts = key.strip().split(None, 1)
    return f"{parts[0].upper()} {normalize_path(parts[1])}" if len(parts) == 2 else key.strip()


def check_ui(spec: UISpec, contract: set[str]) -> list[str]:
    issues: list[str] = []
    ids = [p.id for p in spec.pages]
    files = [p.filename for p in spec.pages]
    if len(set(ids)) != len(ids):
        issues.append("Page ids must be unique")
    if len(set(files)) != len(files):
        issues.append("Page filenames must be unique")
    if "index.html" not in files:
        issues.append("One page must have filename index.html")
    for n in spec.navigation:
        if n.page_id not in ids:
            issues.append(f"Navigation item {n.label!r} points to unknown page id {n.page_id!r}")
    for p in spec.pages:
        unknown = [e for e in p.api_endpoints if endpoint_key(e) not in contract]
        if unknown:
            issues.append(f"Page {p.id} uses endpoints not in the API contract: {unknown}")
    pal = spec.palette
    for name, colour, minimum in (("text", pal.text, 4.5), ("muted", pal.muted, 3.0)):
        for bg_name, bg in (("background", pal.background), ("surface", pal.surface)):
            ratio = contrast_ratio(colour, bg)
            if ratio < minimum:
                issues.append(f"Contrast of {name} {colour} on {bg_name} {bg} is {ratio}:1; needs ≥ {minimum}:1")
    return issues


class UIUXAgent(BaseAgent[UISpec]):
    agent_id = "uiux"
    name = "UI/UX Designer"
    description = AGENTS_BY_ID["uiux"].description
    output_model = UISpec
    depends_on = ("project_manager", "architecture")
    dependency_models = {"project_manager": RequirementsSpec, "architecture": ArchitectureSpec}
    system_prompt = SYSTEM_PROMPT

    async def execute(self, ctx: AgentContext, deps: dict[str, BaseModel]) -> UISpec:
        req: RequirementsSpec = deps["project_manager"]  # type: ignore[assignment]
        arch: ArchitectureSpec = deps["architecture"]  # type: ignore[assignment]
        contract = {endpoint_key(e.key) for e in arch.api_endpoints}
        prompt = PROMPT.format(
            request=ctx.request_text(),
            frs="\n".join(f"- {r.id} {r.title}: {r.description}" for r in req.functional_requirements),
            roles=", ".join(req.user_roles) or "single user type",
            endpoints="\n".join(f"- {e.key}: {e.summary}" for e in arch.api_endpoints),
        )
        return await self.ask_structured(ctx, prompt, UISpec, check=lambda s: check_ui(s, contract), max_tokens=8000)

    def summarize(self, result: UISpec) -> str:
        return (f"UI/UX specification ready: {len(result.pages)} pages, {len(result.components)} components, "
                f"primary colour {result.palette.primary}.")
