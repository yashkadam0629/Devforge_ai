"""Default orchestrator hooks: version checkpoints, plus the Supervisor and Memory agents."""
from __future__ import annotations


def install_default_hooks(orchestrator) -> None:
    from app.services.version_service import CheckpointHook

    try:
        from app.agents.memory_agent import MemoryAgent
        from app.agents.supervisor_agent import SupervisorAgent
    except ImportError:  # agents not available yet
        orchestrator.hooks.append(CheckpointHook())
        return
    orchestrator.hooks.extend([SupervisorAgent(), MemoryAgent(), CheckpointHook()])
