"""Run the Phase 2 core agents end-to-end for one idea (developer tool until the Phase 3
orchestrator exists). Requires a configured LLM API key.

Usage:
  python scripts/run_core_agents.py "Build a simple task management application." --name "Task Manager"
  python scripts/run_core_agents.py --project <existing_project_id> --only frontend backend
"""
from __future__ import annotations

import argparse
import asyncio
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

ORDER = [["project_manager"], ["research"], ["architecture"], ["uiux", "database"], ["frontend", "backend"]]


async def main() -> int:
    from app.config.settings import get_settings
    from app.database.database import init_db, session_scope
    from app.main import seed_agents
    from app.orchestration.event_manager import event_manager
    from app.services.agent_runner import run_agent_now
    from app.services.project_service import ProjectService
    from app.services.settings_service import SettingsService

    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("description", nargs="?")
    parser.add_argument("--name", default=None)
    parser.add_argument("--project", help="Continue an existing project id")
    parser.add_argument("--provider", choices=["groq", "openai", "anthropic", "gemini"])
    parser.add_argument("--model")
    parser.add_argument("--only", nargs="+", help="Run only these agents (dependencies must already exist)")
    args = parser.parse_args()

    get_settings().ensure_directories()
    init_db()
    seed_agents()

    if args.project:
        project_id = args.project
    else:
        if not args.description:
            parser.error("description is required when --project is not given")
        with session_scope() as db:
            project = ProjectService(db).create(
                name=args.name or args.description[:60], description=args.description,
                llm_provider=args.provider or SettingsService.public_view()["default_provider"], llm_model=args.model)
            project_id = project.id
            print(f"Created project {project.name} ({project_id}) in {project.workspace_path}")

    queue = event_manager.subscribe(project_id)

    async def printer():
        while True:
            e = await queue.get()
            print(f"  [{e.get('agent_id') or '-':>15}] {e['message']}")

    printer_task = asyncio.create_task(printer())
    failed = False
    for level in ORDER:
        agents = [a for a in level if not args.only or a in args.only]
        if not agents:
            continue
        results = await asyncio.gather(*(run_agent_now(project_id, a) for a in agents), return_exceptions=True)
        for agent_id, r in zip(agents, results):
            if isinstance(r, Exception):
                failed = True
                print(f"!! {agent_id} failed: {getattr(r, 'message', r)}")
        if failed:
            break
        await asyncio.sleep(0.05)
    await asyncio.sleep(0.1)
    printer_task.cancel()
    print("Done." if not failed else "Stopped because an agent failed (see above).")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
