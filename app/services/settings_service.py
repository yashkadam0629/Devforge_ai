"""Runtime settings editable from the Settings page (stored in `app_settings`).

Env vars remain the source of truth for secrets in production; keys entered in the UI
are encrypted with SecretManager and override the env value for that provider.
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field

from app.config.llm_config import PROVIDER_LABELS, SUPPORTED_PROVIDERS, provider_configs
from app.config.settings import get_settings
from app.database.database import session_scope
from app.database.repositories import SettingsRepository
from app.security.secret_manager import SecretManager, mask_secret
from app.utils.exceptions import ValidationError

KEY_PREFIX = "api_key."
MODEL_PREFIX = "model."
PLAIN_KEYS = {
    "default_provider", "default_language", "default_database",
    "max_parallel_agents", "max_debug_retries", "execution_timeout_seconds", "disabled_agents",
}


@dataclass
class RuntimeSettings:
    default_provider: str | None = None
    api_keys: dict[str, str] = field(default_factory=dict)
    models: dict[str, str] = field(default_factory=dict)
    values: dict[str, str] = field(default_factory=dict)


_secret_manager: SecretManager | None = None


def secret_manager() -> SecretManager:
    global _secret_manager
    if _secret_manager is None:
        _secret_manager = SecretManager(get_settings().secret_key_file)
    return _secret_manager


class SettingsService:
    @staticmethod
    def load_runtime() -> RuntimeSettings:
        rs = RuntimeSettings()
        with session_scope() as db:
            for row in SettingsRepository(db).all():
                if row.key.startswith(KEY_PREFIX) and row.value:
                    rs.api_keys[row.key[len(KEY_PREFIX):]] = secret_manager().decrypt(row.value)
                elif row.key.startswith(MODEL_PREFIX) and row.value:
                    rs.models[row.key[len(MODEL_PREFIX):]] = row.value
                elif row.key == "default_provider":
                    rs.default_provider = row.value
                elif row.value is not None:
                    rs.values[row.key] = row.value
        return rs

    @staticmethod
    def public_view() -> dict:
        """Settings as shown in the UI. API keys are only ever returned masked."""
        settings = get_settings()
        rs = SettingsService.load_runtime()
        configs = provider_configs(settings, overrides=rs.api_keys)
        providers = []
        for name in SUPPORTED_PROVIDERS:
            cfg = configs[name]
            source = "settings" if name in rs.api_keys else ("environment" if cfg.api_key else None)
            providers.append({
                "id": name, "label": PROVIDER_LABELS[name], "configured": cfg.configured,
                "key_source": source, "key_preview": mask_secret(cfg.api_key),
                "model": rs.models.get(name) or cfg.default_model,
            })
        v = rs.values
        return {
            "default_provider": rs.default_provider or settings.default_llm_provider,
            "providers": providers,
            "default_language": v.get("default_language", "python"),
            "default_database": v.get("default_database", "sqlite"),
            "max_parallel_agents": int(v.get("max_parallel_agents", settings.max_parallel_agents)),
            "max_debug_retries": int(v.get("max_debug_retries", settings.max_debug_retries)),
            "execution_timeout_seconds": int(v.get("execution_timeout_seconds", settings.execution_timeout_seconds)),
            "disabled_agents": json.loads(v.get("disabled_agents", "[]")),
            "agents": SettingsService._agents(json.loads(v.get("disabled_agents", "[]"))),
        }

    @staticmethod
    def _agents(disabled: list[str]) -> list[dict]:
        from app.orchestration.agent_registry import AGENT_CATALOG
        from app.orchestration.workflow_manager import NODES_BY_ID

        return [{"id": a.id, "name": a.name, "description": a.description, "implemented": a.implemented,
                 "optional": a.id in NODES_BY_ID and NODES_BY_ID[a.id].optional, "enabled": a.id not in disabled}
                for a in AGENT_CATALOG]

    @staticmethod
    def update(payload: dict) -> dict:
        with session_scope() as db:
            repo = SettingsRepository(db)
            for name, key in (payload.get("api_keys") or {}).items():
                if name not in SUPPORTED_PROVIDERS:
                    raise ValidationError(f"Unknown provider '{name}'")
                if key is None or key == "":
                    repo.delete(KEY_PREFIX + name)  # empty value clears a UI-stored key
                else:
                    repo.set(KEY_PREFIX + name, secret_manager().encrypt(key.strip()), is_secret=True)
            for name, model in (payload.get("models") or {}).items():
                if name not in SUPPORTED_PROVIDERS:
                    raise ValidationError(f"Unknown provider '{name}'")
                repo.set(MODEL_PREFIX + name, model.strip() or None)
            if payload.get("default_provider"):
                if payload["default_provider"] not in SUPPORTED_PROVIDERS:
                    raise ValidationError("Unknown default provider")
                repo.set("default_provider", payload["default_provider"])
            if payload.get("disabled_agents") is not None:
                from app.orchestration.workflow_manager import NODES_BY_ID

                required = [a for a in payload["disabled_agents"] if not (a in NODES_BY_ID and NODES_BY_ID[a].optional)]
                if required:
                    raise ValidationError(f"Only optional agents can be disabled: {required}")
            for key in PLAIN_KEYS - {"default_provider"}:
                if key in payload and payload[key] is not None:
                    val = payload[key]
                    repo.set(key, json.dumps(val) if isinstance(val, list) else str(val))

        from app.services.llm_service import reset_llm_service

        reset_llm_service()  # pick up new keys/models on next call
        return SettingsService.public_view()
