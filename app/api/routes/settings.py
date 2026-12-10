"""Settings endpoints. API keys are write-only: responses only ever contain masks."""
from __future__ import annotations

from fastapi import APIRouter

from app.api.schemas import LLMTestRequest, LLMTestResponse, SettingsUpdate
from app.orchestration.event_manager import event_manager
from app.services.llm_service import CallContext, get_llm_service
from app.services.settings_service import SettingsService

router = APIRouter(prefix="/api/settings", tags=["settings"])


@router.get("")
def read_settings():
    return SettingsService.public_view()


@router.put("")
async def update_settings(body: SettingsUpdate):
    view = SettingsService.update(body.model_dump(exclude_none=True))
    changed = sorted(k for k in body.model_dump(exclude_none=True) if k != "api_keys")
    if body.api_keys:
        changed.append(f"api_keys({', '.join(sorted(body.api_keys))})")
    await event_manager.emit("settings.updated", "Settings updated: " + ", ".join(changed), data={"fields": changed})
    return view


@router.post("/test-llm", response_model=LLMTestResponse)
async def test_llm(body: LLMTestRequest):
    """Makes one real call to the selected provider to verify the key and model."""
    resp = await get_llm_service().complete(
        body.prompt, provider=body.provider, model=body.model, max_tokens=50,
        context=CallContext(agent_id="settings_test"),
    )
    await event_manager.emit("llm.test", f"LLM connection test succeeded ({resp.provider}/{resp.model}).",
                             data={"latency_ms": resp.latency_ms})
    return LLMTestResponse(ok=True, provider=resp.provider, model=resp.model, text=resp.text[:500],
                           input_tokens=resp.input_tokens, output_tokens=resp.output_tokens,
                           latency_ms=resp.latency_ms, estimated_cost_usd=resp.estimated_cost_usd)
