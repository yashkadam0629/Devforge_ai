"""Test configuration: isolated temp DB, workspace and secret key; no real provider keys."""
from __future__ import annotations

import os
import shutil
import tempfile
from pathlib import Path

_TMP = Path(tempfile.mkdtemp(prefix="devforge_test_"))
os.environ.update({
    "APP_ENV": "test",
    "DATABASE_URL": f"sqlite:///{(_TMP / 'test.db').as_posix()}",
    "GENERATED_PROJECTS_DIR": str(_TMP / "generated_projects"),
    "LOGS_DIR": str(_TMP / "logs"),
    "SECRET_KEY_FILE": str(_TMP / "secret.key"),
    "DEFAULT_LLM_PROVIDER": "groq",
})
for _k in ("GROQ_API_KEY", "OPENAI_API_KEY", "ANTHROPIC_API_KEY", "GEMINI_API_KEY", "DEVFORGE_SECRET_KEY"):
    os.environ[_k] = ""

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402


@pytest.fixture(scope="session")
def tmp_root() -> Path:
    return _TMP


@pytest.fixture()
def client():
    from app.main import app

    with TestClient(app) as c:
        yield c


def pytest_sessionfinish(session, exitstatus):
    shutil.rmtree(_TMP, ignore_errors=True)
