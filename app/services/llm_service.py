"""Shared LLM service. Every agent calls this; no agent talks to a provider SDK directly.

Features
- Providers: Groq, OpenAI, Anthropic Claude, Google Gemini (official async SDKs, imported lazily).
- Configurable provider/model per call, with defaults from settings.
- Structured JSON output validated against a Pydantic model, with one repair round-trip.
- Retries with exponential backoff + jitter for rate limits, timeouts and 5xx errors.
- Per-call timeout, provider-specific error mapping, request logging.
- Token usage taken from the provider response (never estimated) and stored in `llm_usage`.
"""
from __future__ import annotations

import asyncio
import json
import logging
import random
import re
import time
from abc import ABC, abstractmethod
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, Literal, TypeVar

from pydantic import BaseModel
from pydantic import ValidationError as PydanticValidationError

from app.config.llm_config import SUPPORTED_PROVIDERS, ProviderConfig, estimate_cost
from app.utils.exceptions import (
    LLMAuthenticationError,
    LLMBadRequestError,
    LLMError,
    LLMNotConfiguredError,
    LLMProviderError,
    LLMRateLimitError,
    LLMResponseFormatError,
    LLMTimeoutError,
)

logger = logging.getLogger(__name__)

T = TypeVar("T", bound=BaseModel)
Role = Literal["user", "assistant"]


# ----------------------------------------------------------------------------- data types
@dataclass
class ChatMessage:
    role: Role
    content: str


@dataclass
class RawCompletion:
    text: str
    input_tokens: int | None
    output_tokens: int | None
    finish_reason: str | None = None


@dataclass
class LLMResponse:
    text: str
    provider: str
    model: str
    input_tokens: int | None
    output_tokens: int | None
    latency_ms: int
    attempts: int
    estimated_cost_usd: float | None = None
    parsed: Any = None
    finish_reason: str | None = None


@dataclass
class UsageRecord:
    provider: str
    model: str
    input_tokens: int | None
    output_tokens: int | None
    estimated_cost_usd: float | None
    latency_ms: int
    success: bool
    error: str | None = None
    project_id: str | None = None
    agent_id: str | None = None


@dataclass
class CallContext:
    project_id: str | None = None
    agent_id: str | None = None
    extra: dict[str, Any] = field(default_factory=dict)


# ----------------------------------------------------------------------------- error mapping
def map_provider_exception(exc: BaseException, provider: str) -> LLMError:
    """Translate any SDK exception into a DevForge LLMError using duck typing.

    All four official SDKs expose an HTTP status as `status_code` (OpenAI/Groq/Anthropic)
    or `code` (google-genai), and name their timeout/connection classes consistently.
    """
    if isinstance(exc, LLMError):
        return exc
    if isinstance(exc, (asyncio.TimeoutError, TimeoutError)):
        return LLMTimeoutError(f"{provider} request timed out", provider=provider)

    name = type(exc).__name__
    status = getattr(exc, "status_code", None)
    if status is None and isinstance(getattr(exc, "code", None), int):
        status = exc.code  # google-genai APIError
    msg = f"{provider}: {name}: {str(exc)[:500]}"

    if "Timeout" in name:
        return LLMTimeoutError(msg, provider=provider)
    if "Connection" in name:
        return LLMProviderError(msg, provider=provider)
    if status in (401, 403) or "Authentication" in name or "PermissionDenied" in name:
        return LLMAuthenticationError(msg, provider=provider)
    if status == 429 or "RateLimit" in name:
        err = LLMRateLimitError(msg, provider=provider)
        err.details["retry_after"] = _retry_after(exc)
        return err
    if isinstance(status, int) and status >= 500:
        return LLMProviderError(msg, provider=provider)
    if status in (400, 404, 413, 422) or "BadRequest" in name or "NotFound" in name:
        return LLMBadRequestError(msg, provider=provider)
    return LLMProviderError(msg, provider=provider)


def _retry_after(exc: BaseException) -> float | None:
    response = getattr(exc, "response", None)
    headers = getattr(response, "headers", None)
    if not headers:
        return None
    value = headers.get("retry-after")
    try:
        return float(value) if value is not None else None
    except (TypeError, ValueError):
        return None


# ----------------------------------------------------------------------------- providers
class BaseProvider(ABC):
    name: str
    supports_json_mode: bool = False

    def __init__(self, api_key: str, *, timeout: float, client: Any = None):
        self.api_key = api_key
        self.timeout = timeout
        self._client = client

    @property
    def client(self):
        if self._client is None:
            self._client = self._build_client()
        return self._client

    @abstractmethod
    def _build_client(self): ...

    @abstractmethod
    async def complete(self, *, system: str | None, messages: list[ChatMessage], model: str,
                       temperature: float, max_tokens: int, json_mode: bool) -> RawCompletion: ...


class _OpenAICompatible(BaseProvider):
    """OpenAI and Groq share the chat-completions shape."""

    supports_json_mode = True
    max_tokens_param = "max_tokens"

    async def complete(self, *, system, messages, model, temperature, max_tokens, json_mode):
        payload_msgs = ([{"role": "system", "content": system}] if system else []) + [
            {"role": m.role, "content": m.content} for m in messages
        ]
        kwargs: dict[str, Any] = {"model": model, "messages": payload_msgs, "temperature": temperature,
                                  self.max_tokens_param: max_tokens}
        if json_mode:
            kwargs["response_format"] = {"type": "json_object"}
        resp = await self.client.chat.completions.create(**kwargs)
        choice = resp.choices[0]
        usage = getattr(resp, "usage", None)
        return RawCompletion(
            text=choice.message.content or "",
            input_tokens=getattr(usage, "prompt_tokens", None),
            output_tokens=getattr(usage, "completion_tokens", None),
            finish_reason=getattr(choice, "finish_reason", None),
        )


class OpenAIProvider(_OpenAICompatible):
    name = "openai"
    max_tokens_param = "max_completion_tokens"

    def _build_client(self):
        from openai import AsyncOpenAI

        return AsyncOpenAI(api_key=self.api_key, timeout=self.timeout, max_retries=0)


class GroqProvider(_OpenAICompatible):
    name = "groq"

    def _build_client(self):
        from groq import AsyncGroq

        return AsyncGroq(api_key=self.api_key, timeout=self.timeout, max_retries=0)


class AnthropicProvider(BaseProvider):
    name = "anthropic"
    supports_json_mode = False  # enforced via prompt + validation

    def _build_client(self):
        from anthropic import AsyncAnthropic

        return AsyncAnthropic(api_key=self.api_key, timeout=self.timeout, max_retries=0)

    async def complete(self, *, system, messages, model, temperature, max_tokens, json_mode):
        kwargs: dict[str, Any] = {
            "model": model, "max_tokens": max_tokens, "temperature": temperature,
            "messages": [{"role": m.role, "content": m.content} for m in messages],
        }
        if system:
            kwargs["system"] = system
        resp = await self.client.messages.create(**kwargs)
        text = "".join(getattr(b, "text", "") for b in resp.content if getattr(b, "type", "") == "text")
        usage = getattr(resp, "usage", None)
        return RawCompletion(
            text=text,
            input_tokens=getattr(usage, "input_tokens", None),
            output_tokens=getattr(usage, "output_tokens", None),
            finish_reason=getattr(resp, "stop_reason", None),
        )


class GeminiProvider(BaseProvider):
    name = "gemini"
    supports_json_mode = True

    def _build_client(self):
        from google import genai
        from google.genai import types

        return genai.Client(api_key=self.api_key,
                            http_options=types.HttpOptions(timeout=int(self.timeout * 1000)))

    async def complete(self, *, system, messages, model, temperature, max_tokens, json_mode):
        from google.genai import types

        contents = [
            types.Content(role="model" if m.role == "assistant" else "user", parts=[types.Part(text=m.content)])
            for m in messages
        ]
        config = types.GenerateContentConfig(
            system_instruction=system or None,
            temperature=temperature,
            max_output_tokens=max_tokens,
            response_mime_type="application/json" if json_mode else None,
        )
        resp = await self.client.aio.models.generate_content(model=model, contents=contents, config=config)
        usage = getattr(resp, "usage_metadata", None)
        finish = None
        if getattr(resp, "candidates", None):
            finish = str(getattr(resp.candidates[0], "finish_reason", None))
        return RawCompletion(
            text=resp.text or "",
            input_tokens=getattr(usage, "prompt_token_count", None),
            output_tokens=getattr(usage, "candidates_token_count", None),
            finish_reason=finish,
        )


PROVIDER_CLASSES: dict[str, type[BaseProvider]] = {
    "openai": OpenAIProvider,
    "groq": GroqProvider,
    "anthropic": AnthropicProvider,
    "gemini": GeminiProvider,
}


# ----------------------------------------------------------------------------- JSON helpers
_FENCE = re.compile(r"```(?:json)?\s*(.*?)```", re.DOTALL | re.IGNORECASE)


def extract_json(text: str) -> Any:
    """Parse JSON from a model reply, tolerating code fences and surrounding prose."""
    text = text.strip()
    candidates = [text]
    candidates += [m.strip() for m in _FENCE.findall(text)]
    for open_ch, close_ch in (("{", "}"), ("[", "]")):
        start, end = text.find(open_ch), text.rfind(close_ch)
        if start != -1 and end > start:
            candidates.append(text[start:end + 1])
    for c in candidates:
        try:
            return json.loads(c)
        except (json.JSONDecodeError, ValueError):
            continue
    raise LLMResponseFormatError("Model response did not contain valid JSON", details={"response": text[:1000]})


def schema_instruction(schema: type[BaseModel]) -> str:
    return (
        "Respond with a single JSON object only — no markdown, no commentary. "
        "It must validate against this JSON Schema:\n" + json.dumps(schema.model_json_schema(), indent=None)
    )


# ----------------------------------------------------------------------------- service
class LLMService:
    def __init__(
        self,
        *,
        provider_configs: Callable[[], dict[str, ProviderConfig]],
        default_provider: str,
        timeout: float = 120.0,
        max_retries: int = 3,
        retry_base_delay: float = 1.5,
        default_temperature: float = 0.2,
        default_max_tokens: int = 4096,
        usage_sink: Callable[[UsageRecord], None] | None = None,
        provider_factory: Callable[[str, str, float], BaseProvider] | None = None,
    ):
        self._configs = provider_configs
        self.default_provider = default_provider
        self.timeout = timeout
        self.max_retries = max_retries
        self.retry_base_delay = retry_base_delay
        self.default_temperature = default_temperature
        self.default_max_tokens = default_max_tokens
        self._usage_sink = usage_sink
        self._provider_factory = provider_factory or (lambda name, key, timeout: PROVIDER_CLASSES[name](key, timeout=timeout))
        self._cache: dict[tuple[str, str], BaseProvider] = {}

    # -- provider resolution
    def available_providers(self) -> dict[str, dict]:
        return {n: {"configured": c.configured, "default_model": c.default_model} for n, c in self._configs().items()}

    def _resolve(self, provider: str | None, model: str | None) -> tuple[BaseProvider, str]:
        name = (provider or self.default_provider).lower()
        if name not in SUPPORTED_PROVIDERS:
            raise LLMBadRequestError(f"Unsupported provider '{name}'. Choose one of {SUPPORTED_PROVIDERS}")
        cfg = self._configs()[name]
        if not cfg.api_key:
            raise LLMNotConfiguredError(
                f"No API key configured for {name}. Set {name.upper()}_API_KEY in .env or add it in Settings.",
                provider=name,
            )
        key = (name, cfg.api_key)
        if key not in self._cache:
            self._cache = {k: v for k, v in self._cache.items() if k[0] != name}  # drop stale keys
            self._cache[key] = self._provider_factory(name, cfg.api_key, self.timeout)
        return self._cache[key], (model or cfg.default_model)

    # -- core call
    async def complete(
        self,
        prompt: str | list[ChatMessage],
        *,
        system: str | None = None,
        provider: str | None = None,
        model: str | None = None,
        temperature: float | None = None,
        max_tokens: int | None = None,
        json_mode: bool = False,
        context: CallContext | None = None,
    ) -> LLMResponse:
        messages = [ChatMessage("user", prompt)] if isinstance(prompt, str) else list(prompt)
        if not messages:
            raise LLMBadRequestError("At least one message is required")
        backend, model_name = self._resolve(provider, model)
        context = context or CallContext()
        temperature = self.default_temperature if temperature is None else temperature
        max_tokens = max_tokens or self.default_max_tokens
        use_json_mode = json_mode and backend.supports_json_mode

        last_error: LLMError | None = None
        started = time.perf_counter()
        for attempt in range(1, self.max_retries + 2):  # first try + max_retries
            t0 = time.perf_counter()
            try:
                raw = await asyncio.wait_for(
                    backend.complete(system=system, messages=messages, model=model_name,
                                     temperature=temperature, max_tokens=max_tokens, json_mode=use_json_mode),
                    timeout=self.timeout,
                )
            except Exception as exc:  # noqa: BLE001 - mapped below
                err = map_provider_exception(exc, backend.name)
                latency = int((time.perf_counter() - t0) * 1000)
                self._record(UsageRecord(backend.name, model_name, None, None, None, latency, False,
                                         err.message[:1000], context.project_id, context.agent_id))
                logger.warning("LLM call failed provider=%s model=%s attempt=%d error=%s",
                               backend.name, model_name, attempt, err.code)
                last_error = err
                if not err.retryable or attempt > self.max_retries:
                    raise err
                await asyncio.sleep(self._backoff(attempt, err))
                continue

            latency = int((time.perf_counter() - t0) * 1000)
            cost = None
            if raw.input_tokens is not None and raw.output_tokens is not None:
                cost = estimate_cost(backend.name, model_name, raw.input_tokens, raw.output_tokens)
            self._record(UsageRecord(backend.name, model_name, raw.input_tokens, raw.output_tokens, cost,
                                     latency, True, None, context.project_id, context.agent_id))
            logger.info("LLM call ok provider=%s model=%s in=%s out=%s latency_ms=%d",
                        backend.name, model_name, raw.input_tokens, raw.output_tokens, latency)
            return LLMResponse(
                text=raw.text, provider=backend.name, model=model_name,
                input_tokens=raw.input_tokens, output_tokens=raw.output_tokens,
                latency_ms=int((time.perf_counter() - started) * 1000), attempts=attempt,
                estimated_cost_usd=cost, finish_reason=raw.finish_reason,
            )
        raise last_error or LLMProviderError("LLM call failed")  # pragma: no cover

    async def complete_json(
        self,
        prompt: str,
        schema: type[T],
        *,
        system: str | None = None,
        repair_attempts: int = 1,
        **kwargs,
    ) -> LLMResponse:
        """Call the model and return `response.parsed` as a validated instance of `schema`."""
        sys_prompt = "\n\n".join(p for p in (system, schema_instruction(schema)) if p)
        messages = [ChatMessage("user", prompt)]
        for round_ in range(repair_attempts + 1):
            resp = await self.complete(messages, system=sys_prompt, json_mode=True, **kwargs)
            try:
                resp.parsed = schema.model_validate(extract_json(resp.text))
                return resp
            except (LLMResponseFormatError, PydanticValidationError) as exc:
                problem = str(exc)[:1500]
                logger.warning("Invalid structured output (round %d): %s", round_ + 1, problem[:200])
                if round_ >= repair_attempts:
                    raise LLMResponseFormatError(
                        f"Model output failed schema validation for {schema.__name__}",
                        provider=resp.provider, details={"error": problem, "response": resp.text[:1000]},
                    ) from exc
                messages += [
                    ChatMessage("assistant", resp.text),
                    ChatMessage("user", f"That response was invalid: {problem}\nReturn corrected JSON only."),
                ]
        raise AssertionError("unreachable")  # pragma: no cover

    # -- helpers
    def _backoff(self, attempt: int, err: LLMError) -> float:
        retry_after = err.details.get("retry_after") if err.details else None
        if retry_after:
            return min(float(retry_after), 60.0)
        return min(self.retry_base_delay * (2 ** (attempt - 1)) + random.uniform(0, 0.5), 30.0)

    def _record(self, rec: UsageRecord) -> None:
        if self._usage_sink:
            try:
                self._usage_sink(rec)
            except Exception:  # pragma: no cover - usage tracking must never break calls
                logger.exception("Failed to record LLM usage")


# ----------------------------------------------------------------------------- app wiring
def db_usage_sink(rec: UsageRecord) -> None:
    from app.database.database import session_scope
    from app.database.repositories import LLMUsageRepository

    with session_scope() as db:
        LLMUsageRepository(db).add(
            project_id=rec.project_id, agent_id=rec.agent_id, provider=rec.provider, model=rec.model,
            input_tokens=rec.input_tokens, output_tokens=rec.output_tokens,
            estimated_cost_usd=rec.estimated_cost_usd, latency_ms=rec.latency_ms,
            success=rec.success, error=rec.error,
        )


_service: LLMService | None = None


def get_llm_service() -> LLMService:
    """Process-wide LLM service using env settings + keys saved in the Settings page."""
    global _service
    if _service is None:
        from app.config.llm_config import provider_configs
        from app.config.settings import get_settings
        from app.services.settings_service import SettingsService

        settings = get_settings()

        def configs():
            stored = SettingsService.load_runtime()
            return provider_configs(settings, overrides=stored.api_keys) if not stored.models else {
                n: ProviderConfig(c.name, c.api_key, stored.models.get(n) or c.default_model)
                for n, c in provider_configs(settings, overrides=stored.api_keys).items()
            }

        def default_provider() -> str:
            return SettingsService.load_runtime().default_provider or settings.default_llm_provider

        _service = LLMService(
            provider_configs=configs,
            default_provider=default_provider(),
            timeout=settings.llm_timeout_seconds,
            max_retries=settings.llm_max_retries,
            retry_base_delay=settings.llm_retry_base_delay,
            default_temperature=settings.llm_temperature,
            default_max_tokens=settings.llm_max_output_tokens,
            usage_sink=db_usage_sink,
        )
    return _service


def reset_llm_service() -> None:
    global _service
    _service = None
