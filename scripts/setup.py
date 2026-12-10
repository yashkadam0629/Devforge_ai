"""First-time setup: create .env from the template, create folders, initialise the database.

Usage:  python scripts/setup.py
"""
from __future__ import annotations

import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def main() -> None:
    if sys.version_info < (3, 11):
        sys.exit(f"DevForge AI needs Python 3.11 or newer (found {sys.version.split()[0]}). "
                 "Install it from https://www.python.org/downloads/")
    env, example = ROOT / ".env", ROOT / ".env.example"
    if not env.exists():
        shutil.copy(example, env)
        print("Created .env from .env.example – add at least one LLM API key.")
    else:
        print(".env already exists – leaving it unchanged.")

    from app.config.settings import get_settings
    from app.database.database import init_db
    from app.main import seed_agents

    get_settings().ensure_directories()
    init_db()
    seed_agents()
    print("Database initialised and agent catalogue seeded.")
    print("Start the server with:  uvicorn app.main:app --reload")


if __name__ == "__main__":
    main()
