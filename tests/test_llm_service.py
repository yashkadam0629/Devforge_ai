"""LLM service tests. Provider SDK clients are replaced by fakes with the same shape,
so retries, error mapping, JSON validation and usage tracking are exercised for real
without network access or API keys."""
from __future__ import annotations

from types import SimpleNamespace

import pytest
from pydantic import BaseModel

from app.config.llm_config import ProviderConfig, estimate_cost
from app.services.llm_service import (
    AnthropicProvider,
    BaseProvider,
    ChatMessage,
    GeminiProvider,
    GroqProvider,
    LLMService,
    OpenAIProvider,
    RawCompletion,
    extract_json,
    map_provider_exception,
)
from app.utils.exceptions import (
    LLMAuthenticationError,
    LLMBadRequestError,
    LLMNotConfiguredError,
    LLMProviderError,
    LLMRateLimitError,
    LLMResponseFormatError,
    LLMTimeoutError,
)


class FakeSDKError(Exception):
    def __init__(self, status_code, msg="boom"):
        super().__init__(msg)
        self.status_code = status_code
        self.response = SimpleNamespace(headers={})


class ScriptedProvider(BaseProvider):
    """Returns/raises items from a script in order and records every call."""

    name = "groq"
    supports_json_mode = True

    def __init__(self, script):
        super().__init__("k", timeout=5)
        self.script = list(script)
        self.calls = []

    def _build_client(self):
        return None

    async def complete(self, **kwargs):
        self.calls.append(kwargs)
        item = self.script.pop(0)
        if isinstance(item, BaseException):
            raise item
        return item


def make_service(provider: BaseProvider, *, key="secret", usage=None, max_retries=2):
    configs = lambda: {  # noqa: E731
        n: ProviderConfig(n, key if n == "groq" else None, "test-model") for n in ("groq", "openai", "anthropic", "gemini")
    }
    return LLMService(provider_configs=configs, default_provider="groq", max_retries=max_retries,
                      retry_base_delay=0.0, usage_sink=(usage.append if usage is not None else None),
                      provider_factory=lambda *_: provider)


@pytest.mark.asyncio
async def test_complete_success_records_real_usage():
    usage = []
    svc = make_service(ScriptedProvider([RawCompletion("hello", 12, 3)]), usage=usage)
    resp = await svc.complete("hi", system="be brief")
    assert resp.text == "hello" and resp.input_tokens == 12 and resp.output_tokens == 3
    assert resp.attempts == 1 and resp.model == "test-model"
    assert len(usage) == 1 and usage[0].success and usage[0].input_tokens == 12
    assert usage[0].estimated_cost_usd is None  # no pricing configured -> no invented cost


@pytest.mark.asyncio
async def test_retries_rate_limit_then_succeeds():
    usage = []
    prov = ScriptedProvider([FakeSDKError(429), FakeSDKError(503), RawCompletion("ok", 1, 1)])
    resp = await make_service(prov, usage=usage).complete("hi")
    assert resp.text == "ok" and resp.attempts == 3
    assert [u.success for u in usage] == [False, False, True]


@pytest.mark.asyncio
async def test_auth_error_is_not_retried():
    prov = ScriptedProvider([FakeSDKError(401), RawCompletion("never", 1, 1)])
    with pytest.raises(LLMAuthenticationError):
        await make_service(prov).complete("hi")
    assert len(prov.calls) == 1


@pytest.mark.asyncio
async def test_gives_up_after_retry_limit():
    prov = ScriptedProvider([FakeSDKError(429)] * 5)
    with pytest.raises(LLMRateLimitError):
        await make_service(prov, max_retries=2).complete("hi")
    assert len(prov.calls) == 3  # 1 try + 2 retries


@pytest.mark.asyncio
async def test_missing_key_raises_not_configured():
    with pytest.raises(LLMNotConfiguredError):
        await make_service(ScriptedProvider([]), key=None).complete("hi")


@pytest.mark.asyncio
async def test_unknown_provider_rejected():
    with pytest.raises(LLMBadRequestError):
        await make_service(ScriptedProvider([])).complete("hi", provider="nope")


class Plan(BaseModel):
    title: str
    steps: list[str]


@pytest.mark.asyncio
async def test_complete_json_validates_schema():
    prov = ScriptedProvider([RawCompletion('```json\n{"title": "T", "steps": ["a", "b"]}\n```', 5, 5)])
    resp = await make_service(prov).complete_json("plan it", Plan)
    assert isinstance(resp.parsed, Plan) and resp.parsed.steps == ["a", "b"]
    assert prov.calls[0]["json_mode"] is True
    assert "JSON Schema" in prov.calls[0]["system"]


@pytest.mark.asyncio
async def test_complete_json_repairs_once():
    prov = ScriptedProvider([RawCompletion('{"title": "T"}', 5, 5), RawCompletion('{"title": "T", "steps": []}', 5, 5)])
    resp = await make_service(prov).complete_json("plan it", Plan)
    assert resp.parsed.steps == []
    repair_msgs = prov.calls[1]["messages"]
    assert repair_msgs[1].role == "assistant" and "invalid" in repair_msgs[2].content


@pytest.mark.asyncio
async def test_complete_json_fails_after_repairs_exhausted():
    prov = ScriptedProvider([RawCompletion("not json", 1, 1)] * 4)
    with pytest.raises(LLMResponseFormatError):
        await make_service(prov, max_retries=0).complete_json("x", Plan, repair_attempts=1)


def test_extract_json_variants():
    assert extract_json('{"a": 1}') == {"a": 1}
    assert extract_json('Sure! Here it is:\n{"a": [1,2]}\nThanks') == {"a": [1, 2]}
    assert extract_json("```\n[1, 2]\n```") == [1, 2]
    with pytest.raises(LLMResponseFormatError):
        extract_json("nothing here")


@pytest.mark.parametrize("exc,expected", [
    (FakeSDKError(429), LLMRateLimitError),
    (FakeSDKError(401), LLMAuthenticationError),
    (FakeSDKError(500), LLMProviderError),
    (FakeSDKError(400), LLMBadRequestError),
    (TimeoutError(), LLMTimeoutError),
    (type("APIConnectionError", (Exception,), {})(), LLMProviderError),
    (type("APITimeoutError", (Exception,), {})(), LLMTimeoutError),
])
def test_error_mapping(exc, expected):
    assert isinstance(map_provider_exception(exc, "x"), expected)


def test_error_mapping_google_style_code():
    err = Exception("quota")
    err.code = 429
    assert isinstance(map_provider_exception(err, "gemini"), LLMRateLimitError)


def test_real_sdk_exceptions_map_correctly():
    import httpx
    import openai

    req = httpx.Request("POST", "https://api.openai.com/v1/chat/completions")
    resp = httpx.Response(429, request=req, headers={"retry-after": "2"})
    mapped = map_provider_exception(openai.RateLimitError("slow down", response=resp, body=None), "openai")
    assert isinstance(mapped, LLMRateLimitError) and mapped.details["retry_after"] == 2.0


def test_estimate_cost_uses_configured_pricing_only():
    pricing = {"openai:m": {"input_per_million": 1.0, "output_per_million": 2.0}}
    assert estimate_cost("openai", "m", 1_000_000, 500_000, pricing) == 2.0
    assert estimate_cost("openai", "other", 10, 10, pricing) is None


# --- adapter payload/response parsing against SDK-shaped fakes ------------------
class _Recorder:
    def __init__(self, result):
        self.result, self.kwargs = result, None

    async def create(self, **kwargs):
        self.kwargs = kwargs
        return self.result


@pytest.mark.asyncio
@pytest.mark.parametrize("cls,tok_param", [(OpenAIProvider, "max_completion_tokens"), (GroqProvider, "max_tokens")])
async def test_openai_compatible_adapter(cls, tok_param):
    result = SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content="hi"), finish_reason="stop")],
                             usage=SimpleNamespace(prompt_tokens=7, completion_tokens=2))
    rec = _Recorder(result)
    client = SimpleNamespace(chat=SimpleNamespace(completions=rec))
    out = await cls("k", timeout=5, client=client).complete(
        system="sys", messages=[ChatMessage("user", "q")], model="m", temperature=0.1, max_tokens=99, json_mode=True)
    assert out.text == "hi" and out.input_tokens == 7 and out.output_tokens == 2
    assert rec.kwargs["messages"][0] == {"role": "system", "content": "sys"}
    assert rec.kwargs[tok_param] == 99 and rec.kwargs["response_format"] == {"type": "json_object"}


@pytest.mark.asyncio
async def test_anthropic_adapter():
    result = SimpleNamespace(content=[SimpleNamespace(type="text", text="a"), SimpleNamespace(type="text", text="b")],
                             usage=SimpleNamespace(input_tokens=4, output_tokens=6), stop_reason="end_turn")
    rec = _Recorder(result)
    out = await AnthropicProvider("k", timeout=5, client=SimpleNamespace(messages=rec)).complete(
        system="sys", messages=[ChatMessage("user", "q")], model="m", temperature=0, max_tokens=10, json_mode=True)
    assert out.text == "ab" and out.input_tokens == 4 and out.output_tokens == 6
    assert rec.kwargs["system"] == "sys" and "response_format" not in rec.kwargs


@pytest.mark.asyncio
async def test_gemini_adapter():
    class Models:
        async def generate_content(self, **kwargs):
            self.kwargs = kwargs
            return SimpleNamespace(text='{"x":1}', candidates=[SimpleNamespace(finish_reason="STOP")],
                                   usage_metadata=SimpleNamespace(prompt_token_count=9, candidates_token_count=3))

    models = Models()
    client = SimpleNamespace(aio=SimpleNamespace(models=models))
    out = await GeminiProvider("k", timeout=5, client=client).complete(
        system="sys", messages=[ChatMessage("user", "q"), ChatMessage("assistant", "a")], model="g",
        temperature=0, max_tokens=10, json_mode=True)
    assert out.input_tokens == 9 and out.output_tokens == 3
    cfg = models.kwargs["config"]
    assert cfg.response_mime_type == "application/json" and cfg.system_instruction == "sys"
    assert [c.role for c in models.kwargs["contents"]] == ["user", "model"]
