"""Catalogue of DevForge agents.

The catalogue and seeds it into the database so the dashboard can show
the planned agents honestly (with `implemented=False`). Each phase flips `implemented`
for the agents it delivers, and Phase 3 adds runtime registration of agent classes.
"""
from __future__ import annotations

import importlib
from dataclasses import dataclass


@dataclass(frozen=True)
class AgentSpec:
    id: str
    name: str
    description: str
    module: str
    phase: int
    implemented: bool = False
    class_name: str | None = None


AGENT_CATALOG: tuple[AgentSpec, ...] = (
    AgentSpec("project_manager", "Project Manager", "Turns ideas into structured requirements, tasks and milestones.", "app.agents.project_manager_agent", 2, implemented=True, class_name="ProjectManagerAgent"),
    AgentSpec("research", "Research", "Recommends technologies using RAG over the local knowledge base.", "app.agents.research_agent", 2, implemented=True, class_name="ResearchAgent"),
    AgentSpec("architecture", "System Architect", "Designs modules, folder structure and API contracts.", "app.agents.architecture_agent", 2, implemented=True, class_name="ArchitectureAgent"),
    AgentSpec("uiux", "UI/UX Designer", "Produces page layouts, navigation, palette and component specs.", "app.agents.uiux_agent", 2, implemented=True, class_name="UIUXAgent"),
    AgentSpec("database", "Database Engineer", "Designs schemas, SQLAlchemy models and migrations.", "app.agents.database_agent", 2, implemented=True, class_name="DatabaseAgent"),
    AgentSpec("frontend", "Frontend Developer", "Generates responsive HTML, CSS and vanilla JavaScript.", "app.agents.frontend_agent", 2, implemented=True, class_name="FrontendAgent"),
    AgentSpec("backend", "Backend Developer", "Generates FastAPI endpoints, business logic and auth.", "app.agents.backend_agent", 2, implemented=True, class_name="BackendAgent"),
    AgentSpec("integration", "Integration", "Connects frontend, backend, database and external APIs.", "app.agents.integration_agent", 5, implemented=True, class_name="IntegrationAgent"),
    AgentSpec("code_review", "Code Reviewer", "Static + LLM review for bugs, duplication and standards.", "app.agents.code_review_agent", 5, implemented=True, class_name="CodeReviewAgent"),
    AgentSpec("testing", "Testing", "Generates and runs Pytest/HTTPX tests in the sandbox.", "app.agents.testing_agent", 5, implemented=True, class_name="TestingAgent"),
    AgentSpec("debugging", "Debugging", "Analyses real failures and applies validated fixes.", "app.agents.debugging_agent", 5, implemented=True, class_name="DebuggingAgent"),
    AgentSpec("security", "Security", "Scans for secrets, unsafe configs and vulnerable deps.", "app.agents.security_agent", 5, implemented=True, class_name="SecurityAgent"),
    AgentSpec("performance", "Performance", "Finds inefficient code, slow endpoints and N+1 queries.", "app.agents.performance_agent", 5, implemented=True, class_name="PerformanceAgent"),
    AgentSpec("documentation", "Documentation", "Writes README, API and architecture docs.", "app.agents.documentation_agent", 8, implemented=True, class_name="DocumentationAgent"),
    AgentSpec("dependency", "Dependency", "Builds requirements.txt and checks compatibility.", "app.agents.dependency_agent", 6, implemented=True, class_name="DependencyAgent"),
    AgentSpec("deployment", "Deployment", "Prepares Dockerfiles, compose and deploy scripts.", "app.agents.deployment_agent", 8, implemented=True, class_name="DeploymentAgent"),
    AgentSpec("memory", "Memory", "Maintains persistent project-specific memory.", "app.agents.memory_agent", 6, implemented=True, class_name="MemoryAgent"),
    AgentSpec("supervisor", "Supervisor", "Monitors agents, validates outputs and manages retries.", "app.agents.supervisor_agent", 6, implemented=True, class_name="SupervisorAgent"),
)

AGENTS_BY_ID = {a.id: a for a in AGENT_CATALOG}


def load_agent(agent_id: str):
    """Instantiate an implemented agent by id."""
    from app.utils.exceptions import NotFoundError, ValidationError

    spec = AGENTS_BY_ID.get(agent_id)
    if spec is None:
        raise NotFoundError(f"Unknown agent '{agent_id}'")
    if not spec.implemented or not spec.class_name:
        raise ValidationError(f"Agent '{agent_id}' is not implemented yet (planned for phase {spec.phase})")
    module = importlib.import_module(spec.module)
    return getattr(module, spec.class_name)()
