"""A scripted LLM provider plugged into the REAL LLMService (so JSON parsing, schema
validation, repairs and usage tracking all run exactly as in production)."""
from __future__ import annotations

import json
from collections.abc import Callable

from app.config.llm_config import ProviderConfig
from app.services.llm_service import BaseProvider, LLMService, RawCompletion, db_usage_sink

Responder = Callable[[str, str], str]  # (system, prompt) -> text


class RoutedProvider(BaseProvider):
    name = "groq"
    supports_json_mode = True

    def __init__(self):
        super().__init__("test-key", timeout=5)
        self.routes: list[tuple[Callable[[str, str], bool], list]] = []
        self.calls: list[tuple[str, str]] = []

    def _build_client(self):
        return None

    def on(self, predicate: str | Callable[[str, str], bool], *responses):
        """Register responses (str, dict -> JSON, or callable) for prompts matching predicate.
        Multiple responses are returned in order; the last one repeats."""
        pred = (lambda s, p, needle=predicate: needle in p) if isinstance(predicate, str) else predicate
        self.routes.append((pred, list(responses)))
        return self

    async def complete(self, *, system, messages, model, temperature, max_tokens, json_mode):
        prompt = messages[-1].content
        self.calls.append((system or "", prompt))
        for pred, responses in self.routes:
            if pred(system or "", prompt):
                r = responses.pop(0) if len(responses) > 1 else responses[0]
                if callable(r):
                    r = r(system or "", prompt)
                text = json.dumps(r) if isinstance(r, (dict, list)) else r
                return RawCompletion(text=text, input_tokens=len(prompt) // 4, output_tokens=len(text) // 4,
                                     finish_reason="stop")
        raise AssertionError(f"No fake response for prompt starting: {prompt[:200]!r}")


def make_llm(provider: RoutedProvider) -> LLMService:
    configs = lambda: {n: ProviderConfig(n, "k", "fake-model") for n in ("groq", "openai", "anthropic", "gemini")}  # noqa: E731
    return LLMService(provider_configs=configs, default_provider="groq", max_retries=0, retry_base_delay=0,
                      provider_factory=lambda *_: provider, usage_sink=db_usage_sink)
