from pathlib import Path

from sqlalchemy import select

from app.database.database import session_scope
from app.database.models import AppSetting, LLMUsage


def _create(client, **overrides):
    body = {"name": "Task Manager", "description": "Build a simple task management application."}
    body.update(overrides)
    return client.post("/api/projects", json=body)


def test_health(client):
    assert client.get("/api/health").json()["status"] == "ok"


def test_root_redirects_to_dashboard(client):
    r = client.get("/", follow_redirects=False)
    assert r.status_code in (302, 307) and r.headers["location"] == "/ui/dashboard.html"
    assert client.get("/ui/dashboard.html").status_code == 200


def test_create_project_creates_workspace_and_memory(client):
    r = _create(client, requirements="Users, tasks, due dates")
    assert r.status_code == 201, r.text
    p = r.json()
    assert p["status"] == "draft" and p["llm_provider"] == "groq" and p["frontend_choice"] == "html-css-vanilla-js"

    files = client.get(f"/api/projects/{p['id']}/files").json()
    dirs = {f["path"] for f in files if f["type"] == "dir"}
    assert {"frontend", "backend", "database", "tests", "documentation", "deployment"} <= dirs

    memory = client.get(f"/api/projects/{p['id']}/memory/requirements").json()
    assert memory["original_request"]["requirements"] == "Users, tasks, due dates"

    logs = client.get(f"/api/projects/{p['id']}/logs").json()
    assert any(e["event_type"] == "project.created" for e in logs)


def test_duplicate_names_get_unique_slugs(client):
    a, b = _create(client, name="Same Name").json(), _create(client, name="Same Name").json()
    assert a["slug"] != b["slug"]


def test_validation_errors_are_structured(client):
    r = _create(client, name="x", description="short")
    assert r.status_code == 422
    fields = {e["field"] for e in r.json()["details"]["errors"]}
    assert {"name", "description"} <= fields
    assert client.post("/api/projects", json={"name": "Okay", "description": "valid description", "llm_provider": "bogus"}).status_code == 422


def test_get_missing_project_404(client):
    r = client.get("/api/projects/doesnotexist")
    assert r.status_code == 404 and r.json()["error"] == "not_found"


def test_delete_requires_confirmation(client, tmp_root):
    p = _create(client, name="Delete Me").json()
    assert client.delete(f"/api/projects/{p['id']}").status_code == 422
    workspace = tmp_root / "generated_projects" / p["slug"]
    assert workspace.exists()
    assert client.delete(f"/api/projects/{p['id']}?confirm=true").status_code == 204
    assert not workspace.exists()
    assert client.get(f"/api/projects/{p['id']}").status_code == 404


def test_list_and_status_counts(client):
    _create(client, name="Counted")
    projects = client.get("/api/projects").json()
    status = client.get("/api/system/status").json()
    assert status["projects"]["total"] >= len(projects) >= 1
    assert status["agents"]["total"] == 18
    assert status["database"] == "ok"


def test_agents_catalogue_seeded(client):
    agents = client.get("/api/agents").json()
    ids = {a["id"] for a in agents}
    assert {"project_manager", "supervisor", "debugging"} <= ids
    from app.orchestration.agent_registry import AGENT_CATALOG
    implemented = {a["id"] for a in agents if a["implemented"]}
    assert implemented == {a.id for a in AGENT_CATALOG if a.implemented}
    assert {"project_manager", "backend", "testing", "debugging"} <= implemented


def test_settings_keys_are_masked_and_encrypted(client):
    secret = "gsk_live_abcdefghijklmnopqrstuv"
    r = client.put("/api/settings", json={"api_keys": {"groq": secret}, "models": {"groq": "llama-x"},
                                          "max_debug_retries": 4})
    assert r.status_code == 200, r.text
    assert secret not in r.text
    groq = next(p for p in r.json()["providers"] if p["id"] == "groq")
    assert groq["configured"] and groq["key_source"] == "settings" and groq["model"] == "llama-x"
    assert r.json()["max_debug_retries"] == 4
    assert secret not in client.get("/api/settings").text

    with session_scope() as db:
        stored = db.scalar(select(AppSetting).where(AppSetting.key == "api_key.groq"))
        assert stored.is_secret and secret not in stored.value

    # clearing removes it again
    r = client.put("/api/settings", json={"api_keys": {"groq": ""}})
    assert not next(p for p in r.json()["providers"] if p["id"] == "groq")["configured"]


def test_settings_rejects_unknown_provider(client):
    assert client.put("/api/settings", json={"api_keys": {"foo": "x"}}).status_code == 422


def test_llm_test_without_key_reports_not_configured(client):
    r = client.post("/api/settings/test-llm", json={"provider": "openai"})
    assert r.status_code == 400 and r.json()["error"] == "llm_not_configured"


def test_llm_test_failure_is_recorded_as_usage(client, monkeypatch):
    """With a key saved, a provider failure is mapped and recorded (no fake success)."""
    from app.services import llm_service

    class Boom(llm_service.BaseProvider):
        name = "groq"

        def _build_client(self):
            return None

        async def complete(self, **_):
            err = Exception("invalid key")
            err.status_code = 401
            raise err

    client.put("/api/settings", json={"api_keys": {"groq": "gsk_fake_key_for_test_123"}})
    svc = llm_service.get_llm_service()
    monkeypatch.setattr(svc, "_provider_factory", lambda *_: Boom("k", timeout=1))
    svc._cache.clear()
    r = client.post("/api/settings/test-llm", json={"provider": "groq"})
    assert r.status_code == 401 and r.json()["error"] == "llm_auth_error"
    with session_scope() as db:
        row = db.scalars(select(LLMUsage).order_by(LLMUsage.id.desc())).first()
        assert row.success is False and row.input_tokens is None
    client.put("/api/settings", json={"api_keys": {"groq": ""}})


def test_websocket_receives_real_events(client):
    with client.websocket_connect("/ws") as ws:
        assert ws.receive_json()["event_type"] == "ws.connected"
        p = _create(client, name="Live Event").json()
        evt = ws.receive_json()
        assert evt["event_type"] == "project.created" and evt["project_id"] == p["id"] and evt["id"]


def test_workspace_paths_stay_under_generated_projects(client, tmp_root):
    p = _create(client, name="../../etc").json()
    assert ".." not in p["slug"]
    ws = (tmp_root / "generated_projects" / p["slug"]).resolve()
    assert (tmp_root / "generated_projects").resolve() in ws.parents and Path(ws).is_dir()


def test_timestamps_are_utc_aware(client):
    p = _create(client, name="Clock").json()
    assert p["created_at"].endswith("+00:00") or p["created_at"].endswith("Z")


def test_cors_origins_parse_from_comma_separated_env(monkeypatch):
    from app.config.settings import Settings

    monkeypatch.setenv("CORS_ORIGINS", "http://a.test, http://b.test")
    assert Settings().cors_origins == ["http://a.test", "http://b.test"]


def test_agent_status_and_run_endpoints(client):
    p = _create(client, name="Agent API").json()
    agents = {a["id"]: a for a in client.get(f"/api/projects/{p['id']}/agents").json()}
    assert agents["project_manager"]["ready"] and agents["project_manager"]["status"] == "waiting"
    assert not agents["research"]["ready"] and agents["research"]["depends_on"] == ["project_manager"]
    r = client.post(f"/api/projects/{p['id']}/agents/research/run")
    assert r.status_code == 409 and r.json()["error"] == "missing_dependency"
    from app.orchestration.agent_registry import AGENT_CATALOG
    missing = [a.id for a in AGENT_CATALOG if not a.implemented]
    if missing:
        r = client.post(f"/api/projects/{p['id']}/agents/{missing[0]}/run")
        assert r.status_code == 422 and "not implemented" in r.json()["message"]
    assert client.post(f"/api/projects/{p['id']}/agents/nope/run").status_code == 422
    assert client.get(f"/api/projects/{p['id']}/agents/project_manager/output").status_code == 404


def test_run_agent_in_background_reports_failure_honestly(client):
    """No API key configured: the run starts, fails with a clear LLM error, and is recorded as failed."""
    import time
    p = _create(client, name="No Key").json()
    with client.websocket_connect(f"/ws/{p['id']}") as ws:
        ws.receive_json()
        assert client.post(f"/api/projects/{p['id']}/agents/project_manager/run").status_code == 202
        types = []
        for _ in range(5):
            evt = ws.receive_json()
            types.append(evt["event_type"])
            if evt["event_type"] == "agent.failed":
                assert "No API key configured" in evt["message"]
                break
        assert types[0] == "agent.started" and "agent.failed" in types
    for _ in range(20):
        status = {a["id"]: a for a in client.get(f"/api/projects/{p['id']}/agents").json()}["project_manager"]
        if status["status"] == "failed":
            break
        time.sleep(0.05)
    assert status["status"] == "failed" and "No API key" in status["last_error"]


def test_modify_endpoint_requires_generated_files(client):
    p = client.post("/api/projects", json={"name": "Empty", "description": "Build a simple task management application."}).json()
    r = client.post(f"/api/projects/{p['id']}/modify", json={"request": "Add a search bar"})
    assert r.status_code == 422 and "no generated files" in r.json()["message"]
    assert client.get(f"/api/projects/{p['id']}/versions").json() == []
    assert client.post(f"/api/projects/{p['id']}/versions", json={"label": "empty"}).status_code == 201
    assert client.get(f"/api/projects/{p['id']}/versions/1/download").headers["content-type"] == "application/zip"
    assert client.get(f"/api/projects/{p['id']}/download").status_code == 200
    assert client.get(f"/api/projects/{p['id']}/files/content", params={"path": "../x"}).status_code == 403
