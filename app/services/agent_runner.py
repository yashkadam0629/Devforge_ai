"""Runs single agents in the background and prevents duplicate concurrent runs.

This is the manual "run one agent" path used by the API and the CLI. The Phase 3
orchestrator schedules agents automatically on top of the same BaseAgent.run().
"""
from __future__ import annotations

import asyncio
import logging

from app.agents.base_agent import AgentContext
from app.orchestration.agent_registry import load_agent
from app.utils.exceptions import ConflictError

logger = logging.getLogger(__name__)

_running: dict[tuple[str, str], asyncio.Task] = {}


def is_running(project_id: str, agent_id: str) -> bool:
    task = _running.get((project_id, agent_id))
    return bool(task and not task.done())


def running_agents(project_id: str) -> list[str]:
    return [a for (p, a), t in _running.items() if p == project_id and not t.done()]


async def run_agent_now(project_id: str, agent_id: str, **ctx_kwargs):
    """Run in the current task and return the agent's output model."""
    agent = load_agent(agent_id)
    ctx = AgentContext.for_project(project_id, **ctx_kwargs)
    agent.load_dependencies(ctx)  # fail fast with a clear message before anything starts
    return await agent.run(ctx)


def start_agent(project_id: str, agent_id: str) -> asyncio.Task:
    """Validate, then run the agent in the background. Progress is reported through events."""
    if is_running(project_id, agent_id):
        raise ConflictError(f"Agent '{agent_id}' is already running for this project")
    agent = load_agent(agent_id)
    ctx = AgentContext.for_project(project_id)
    agent.load_dependencies(ctx)

    async def _run():
        try:
            await agent.run(ctx)
        except Exception:  # already recorded + emitted by BaseAgent.run
            logger.info("Background run of %s for %s ended with an error", agent_id, project_id)

    task = asyncio.create_task(_run(), name=f"agent:{project_id}:{agent_id}")
    _running[(project_id, agent_id)] = task
    task.add_done_callback(lambda _t: _running.pop((project_id, agent_id), None))
    return task
