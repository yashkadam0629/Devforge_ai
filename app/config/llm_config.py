"""LLM provider configuration.

Pricing is deliberately NOT hardcoded: provider prices change and the project rule is
"do not invent token usage or costs". Put current prices in `llm_pricing.json` at the
project root (USD per 1M tokens) and costs will be estimated from real token counts.
If no price is configured for a model, the estimated cost is recorded as null.

Example llm_pricing.json:
{
  "openai:gpt-4o-mini": {"input_per_million": 0.15, "output_per_million": 0.60}
}
"""
from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from pathlib import Path

from app.config.settings import BASE_DIR, Settings

logger = logging.getLogger(__name__)

SUPPORTED_PROVIDERS = ("groq", "openai", "anthropic", "gemini")

PROVIDER_LABELS = {
    "groq": "Groq",
    "openai": "OpenAI",
    "anthropic": "Anthropic Claude",
    "gemini": "Google Gemini",
}

PRICING_FILE = BASE_DIR / "llm_pricing.json"


@dataclass(frozen=True)
class ProviderConfig:
    name: str
    api_key: str | None
    default_model: str

    @property
    def configured(self) -> bool:
        return bool(self.api_key)


def provider_configs(settings: Settings, overrides: dict[str, str] | None = None) -> dict[str, ProviderConfig]:
    """Build provider configs. `overrides` holds decrypted keys saved through the UI."""
    overrides = overrides or {}
    env_keys = {
        "groq": settings.groq_api_key,
        "openai": settings.openai_api_key,
        "anthropic": settings.anthropic_api_key,
        "gemini": settings.gemini_api_key,
    }
    models = {
        "groq": settings.groq_model,
        "openai": settings.openai_model,
        "anthropic": settings.anthropic_model,
        "gemini": settings.gemini_model,
    }
    return {
        p: ProviderConfig(name=p, api_key=overrides.get(p) or env_keys[p], default_model=models[p])
        for p in SUPPORTED_PROVIDERS
    }


def load_pricing(path: Path = PRICING_FILE) -> dict[str, dict[str, float]]:
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return {k: v for k, v in data.items() if isinstance(v, dict)}
    except (json.JSONDecodeError, OSError) as exc:
        logger.warning("Could not read pricing file %s: %s", path, exc)
        return {}


def estimate_cost(provider: str, model: str, input_tokens: int, output_tokens: int,
                  pricing: dict[str, dict[str, float]] | None = None) -> float | None:
    pricing = load_pricing() if pricing is None else pricing
    entry = pricing.get(f"{provider}:{model}")
    if not entry:
        return None
    try:
        return round(
            input_tokens / 1_000_000 * float(entry["input_per_million"])
            + output_tokens / 1_000_000 * float(entry["output_per_million"]),
            6,
        )
    except (KeyError, TypeError, ValueError):
        return None
