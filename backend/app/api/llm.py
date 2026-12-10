"""Settings → Models & providers API."""

from __future__ import annotations

import asyncio
import json
from datetime import datetime, timedelta
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Response, status
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy import case, func, select
from sqlalchemy.orm import Session

from app.auth.deps import require_admin, require_user
from app.core.secret_store import get_secret_hint
from app.db.models import LlmModel, LlmProvider, LlmUsage, User, utcnow
from app.db.session import get_db
from app.llm import gateway
from app.llm.errors import LlmError
from app.llm.net import check_base_url_allowed, normalize_base_url
from app.llm.presets import get_preset, presets
from app.llm.probe import probe_model, test_provider
from app.llm.registry import ROLES, api_key_secret_name, role_chains, set_api_key, set_role_chain
from app.llm.types import ChatRequest, Message

router = APIRouter(prefix="/api/llm", tags=["llm"])

ALLOWED_SETTINGS = {"headers", "azure_api_version", "timeout_seconds", "max_tokens_param", "stream_usage"}


# ---------------------------------------------------------------- schemas


class ModelOut(BaseModel):
    id: str
    providerId: str
    modelId: str
    displayName: str | None
    source: str
    enabled: bool
    contextWindow: int | None
    maxOutputTokens: int | None
    supportsTools: bool | None
    supportsStreaming: bool | None
    reasoningEffort: str | None
    carryReasoning: bool | None
    inputPricePerMtok: float | None
    outputPricePerMtok: float | None
    lastProbeAt: datetime | None
    lastProbeError: str | None

    @classmethod
    def of(cls, m: LlmModel) -> ModelOut:
        return cls(
            id=m.id,
            providerId=m.provider_id,
            modelId=m.model_id,
            displayName=m.display_name,
            source=m.source,
            enabled=m.enabled,
            contextWindow=m.context_window,
            maxOutputTokens=m.max_output_tokens,
            supportsTools=m.supports_tools,
            supportsStreaming=m.supports_streaming,
            reasoningEffort=m.reasoning_effort,
            carryReasoning=m.carry_reasoning,
            inputPricePerMtok=m.input_price_per_mtok,
            outputPricePerMtok=m.output_price_per_mtok,
            lastProbeAt=m.last_probe_at,
            lastProbeError=m.last_probe_error,
        )


class ProviderOut(BaseModel):
    id: str
    name: str
    preset: str
    presetLabel: str
    kind: str
    baseUrl: str
    enabled: bool
    hasApiKey: bool
    apiKeyHint: str | None
    settings: dict[str, Any]
    lastTestAt: datetime | None
    lastTestOk: bool | None
    lastTestError: str | None
    modelCount: int
    models: list[ModelOut]


def _provider_out(db: Session, p: LlmProvider, *, enabled_models_only: bool = False) -> ProviderOut:
    hint = get_secret_hint(db, api_key_secret_name(p.id))
    preset = get_preset(p.preset)
    models = [m for m in p.models if m.enabled] if enabled_models_only else list(p.models)
    return ProviderOut(
        id=p.id,
        name=p.name,
        preset=p.preset,
        presetLabel=preset.label if preset else p.preset,
        kind=p.kind,
        baseUrl=p.base_url,
        enabled=p.enabled,
        hasApiKey=hint is not None,
        apiKeyHint=hint,
        settings=p.settings or {},
        lastTestAt=p.last_test_at,
        lastTestOk=p.last_test_ok,
        lastTestError=p.last_test_error,
        modelCount=len(p.models),
        models=[ModelOut.of(m) for m in models],
    )


class ProviderCreate(BaseModel):
    preset: str
    name: str | None = None
    baseUrl: str | None = None
    apiKey: str | None = None
    settings: dict[str, Any] = Field(default_factory=dict)


class ProviderUpdate(BaseModel):
    name: str | None = None
    baseUrl: str | None = None
    # Omit to keep the stored key; "" to remove it.
    apiKey: str | None = None
    enabled: bool | None = None
    settings: dict[str, Any] | None = None


class ModelCreate(BaseModel):
    modelId: str
    displayName: str | None = None
    contextWindow: int | None = None


class ModelUpdate(BaseModel):
    enabled: bool | None = None
    displayName: str | None = None
    contextWindow: int | None = Field(default=None, ge=1)
    maxOutputTokens: int | None = Field(default=None, ge=1)
    supportsTools: bool | None = None
    # "" clears it (provider default).
    reasoningEffort: Literal["", "none", "minimal", "low", "medium", "high"] | None = None
    carryReasoning: bool | None = None
    inputPricePerMtok: float | None = Field(default=None, ge=0)
    outputPricePerMtok: float | None = Field(default=None, ge=0)


class BulkEnable(BaseModel):
    modelIds: list[str]
    enabled: bool = True


class RoleUpdate(BaseModel):
    modelIds: list[str]


class PlaygroundRequest(BaseModel):
    prompt: str = Field(min_length=1, max_length=20_000)
    role: str | None = "main"
    modelId: str | None = None
    system: str | None = None
    maxOutputTokens: int | None = Field(default=1024, ge=1, le=32_000)


# ---------------------------------------------------------------- helpers


def _bad_request(message: str) -> HTTPException:
    return HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail={"message": message})


def _get_provider(db: Session, provider_id: str) -> LlmProvider:
    provider = db.get(LlmProvider, provider_id)
    if provider is None:
        raise HTTPException(status_code=404, detail={"message": "Provider not found"})
    return provider


def _get_model(db: Session, model_id: str) -> LlmModel:
    model = db.get(LlmModel, model_id)
    if model is None:
        raise HTTPException(status_code=404, detail={"message": "Model not found"})
    return model


def _clean_settings(raw: dict[str, Any]) -> dict[str, Any]:
    unknown = set(raw) - ALLOWED_SETTINGS
    if unknown:
        raise _bad_request(f"Unknown provider settings: {', '.join(sorted(unknown))}")
    cleaned = dict(raw)
    if "headers" in cleaned:
        headers = cleaned["headers"] or {}
        if not isinstance(headers, dict) or not all(isinstance(v, str) for v in headers.values()):
            raise _bad_request("headers must be an object of strings")
        blocked = {"authorization", "api-key", "x-api-key", "host"}
        if any(str(k).lower() in blocked for k in headers):
            raise _bad_request("Put API keys in the API key field, not in custom headers.")
    if "timeout_seconds" in cleaned:
        try:
            cleaned["timeout_seconds"] = max(5.0, min(3600.0, float(cleaned["timeout_seconds"])))
        except (TypeError, ValueError) as exc:
            raise _bad_request("timeout_seconds must be a number") from exc
    return cleaned


def _validated_url(raw: str) -> str:
    try:
        url = normalize_base_url(raw)
        check_base_url_allowed(url)
    except LlmError as error:
        raise _bad_request(error.detail or str(error)) from error
    if "YOUR-RESOURCE" in url:
        raise _bad_request("Replace YOUR-RESOURCE with your Azure OpenAI resource name.")
    return url


# ---------------------------------------------------------------- presets & providers


@router.get("/presets")
def list_presets(_user: User = Depends(require_user)):
    return [preset.to_public() for preset in presets()]


@router.get("/providers", response_model=list[ProviderOut])
def list_providers(_user: User = Depends(require_user), db: Session = Depends(get_db)):
    """Providers with their enabled models (the full discovered list is at /providers/{id}/models)."""
    providers = db.scalars(select(LlmProvider).order_by(LlmProvider.created_at)).all()
    return [_provider_out(db, p, enabled_models_only=True) for p in providers]


@router.post("/providers", response_model=ProviderOut, status_code=201)
def create_provider(payload: ProviderCreate, _admin: User = Depends(require_admin), db: Session = Depends(get_db)):
    preset = get_preset(payload.preset)
    if preset is None:
        raise _bad_request(f"Unknown preset '{payload.preset}'")
    base_url = payload.baseUrl if (payload.baseUrl and preset.base_url_editable) else preset.base_url
    if not base_url:
        raise _bad_request("Base URL is required for this provider.")
    if preset.needs_api_key and not (payload.apiKey or "").strip():
        raise _bad_request(f"{preset.label} needs an API key.")
    provider = LlmProvider(
        name=(payload.name or preset.label).strip()[:200] or preset.label,
        preset=preset.id,
        kind=preset.kind,
        base_url=_validated_url(base_url),
        settings=_clean_settings(payload.settings),
        enabled=True,
    )
    db.add(provider)
    db.flush()
    set_api_key(db, provider, payload.apiKey)
    db.commit()
    db.refresh(provider)
    return _provider_out(db, provider)


@router.get("/providers/{provider_id}", response_model=ProviderOut)
def get_provider(provider_id: str, _user: User = Depends(require_user), db: Session = Depends(get_db)):
    return _provider_out(db, _get_provider(db, provider_id))


@router.patch("/providers/{provider_id}", response_model=ProviderOut)
def update_provider(
    provider_id: str, payload: ProviderUpdate, _admin: User = Depends(require_admin), db: Session = Depends(get_db)
):
    provider = _get_provider(db, provider_id)
    preset = get_preset(provider.preset)
    if payload.name is not None:
        provider.name = payload.name.strip()[:200] or provider.name
    if payload.baseUrl is not None:
        if preset is not None and not preset.base_url_editable:
            raise _bad_request(f"The {preset.label} URL is fixed.")
        provider.base_url = _validated_url(payload.baseUrl)
    if payload.enabled is not None:
        provider.enabled = payload.enabled
    if payload.settings is not None:
        provider.settings = _clean_settings(payload.settings)
    if payload.apiKey is not None and preset is not None and preset.needs_api_key and not payload.apiKey.strip():
        raise _bad_request(f"{preset.label} needs an API key; it can be replaced but not removed.")
    set_api_key(db, provider, payload.apiKey)
    db.commit()
    db.refresh(provider)
    return _provider_out(db, provider)


@router.delete("/providers/{provider_id}", status_code=204)
def delete_provider(provider_id: str, _admin: User = Depends(require_admin), db: Session = Depends(get_db)):
    provider = _get_provider(db, provider_id)
    set_api_key(db, provider, "")
    db.delete(provider)
    db.commit()
    return Response(status_code=204)


@router.post("/providers/{provider_id}/test")
async def test_provider_connection(
    provider_id: str, _admin: User = Depends(require_admin), db: Session = Depends(get_db)
):
    return await test_provider(db, _get_provider(db, provider_id))


# ---------------------------------------------------------------- models


@router.get("/providers/{provider_id}/models", response_model=list[ModelOut])
def list_models(provider_id: str, _user: User = Depends(require_user), db: Session = Depends(get_db)):
    return [ModelOut.of(m) for m in _get_provider(db, provider_id).models]


@router.post("/providers/{provider_id}/models", response_model=ModelOut, status_code=201)
def add_model(
    provider_id: str, payload: ModelCreate, _admin: User = Depends(require_admin), db: Session = Depends(get_db)
):
    provider = _get_provider(db, provider_id)
    model_id = payload.modelId.strip()
    if not model_id:
        raise _bad_request("Model name is required.")
    if any(m.model_id == model_id for m in provider.models):
        raise HTTPException(status_code=409, detail={"message": f"{model_id} is already in the list."})
    model = LlmModel(
        provider_id=provider.id,
        model_id=model_id,
        display_name=payload.displayName,
        context_window=payload.contextWindow,
        source="manual",
        enabled=True,
    )
    db.add(model)
    db.commit()
    return ModelOut.of(model)


@router.post("/providers/{provider_id}/models/enable", response_model=list[ModelOut])
def bulk_enable(
    provider_id: str, payload: BulkEnable, _admin: User = Depends(require_admin), db: Session = Depends(get_db)
):
    provider = _get_provider(db, provider_id)
    wanted = set(payload.modelIds)
    changed = []
    for model in provider.models:
        if model.id in wanted:
            model.enabled = payload.enabled
            changed.append(model)
    db.commit()
    return [ModelOut.of(m) for m in changed]


@router.patch("/models/{model_id}", response_model=ModelOut)
def update_model(model_id: str, payload: ModelUpdate, _admin: User = Depends(require_admin), db: Session = Depends(get_db)):
    model = _get_model(db, model_id)
    fields = payload.model_dump(exclude_unset=True)
    mapping = {
        "enabled": "enabled",
        "displayName": "display_name",
        "contextWindow": "context_window",
        "maxOutputTokens": "max_output_tokens",
        "supportsTools": "supports_tools",
        "reasoningEffort": "reasoning_effort",
        "carryReasoning": "carry_reasoning",
        "inputPricePerMtok": "input_price_per_mtok",
        "outputPricePerMtok": "output_price_per_mtok",
    }
    for key, value in fields.items():
        setattr(model, mapping[key], value or None if key == "reasoningEffort" else value)
    db.commit()
    return ModelOut.of(model)


@router.delete("/models/{model_id}", status_code=204)
def delete_model(model_id: str, _admin: User = Depends(require_admin), db: Session = Depends(get_db)):
    db.delete(_get_model(db, model_id))
    db.commit()
    return Response(status_code=204)


@router.post("/models/{model_id}/probe")
async def probe(model_id: str, _admin: User = Depends(require_admin), db: Session = Depends(get_db)):
    model = _get_model(db, model_id)
    result = await probe_model(db, model)
    return {**result, "model": ModelOut.of(model)}


# ---------------------------------------------------------------- roles


def _roles_out(db: Session) -> dict[str, list[dict[str, Any]]]:
    out: dict[str, list[dict[str, Any]]] = {}
    for role, assignments in role_chains(db).items():
        out[role] = [
            {
                "modelRef": a.model.id,
                "modelId": a.model.model_id,
                "providerId": a.model.provider_id,
                "providerName": a.model.provider.name,
                "usable": a.model.enabled and a.model.provider.enabled,
                "supportsTools": a.model.supports_tools,
            }
            for a in assignments
        ]
    return out


@router.get("/roles")
def get_roles(_user: User = Depends(require_user), db: Session = Depends(get_db)):
    return {"roles": list(ROLES), "assignments": _roles_out(db)}


@router.put("/roles/{role}")
def put_role(role: str, payload: RoleUpdate, _admin: User = Depends(require_admin), db: Session = Depends(get_db)):
    try:
        set_role_chain(db, role, payload.modelIds)
    except ValueError as exc:
        raise _bad_request(str(exc)) from exc
    db.commit()
    return {"roles": list(ROLES), "assignments": _roles_out(db)}


# ---------------------------------------------------------------- playground & usage


def _sse(event: str, data: dict[str, Any]) -> str:
    return f"event: {event}\ndata: {json.dumps(data)}\n\n"


@router.post("/playground")
async def playground(payload: PlaygroundRequest, _user: User = Depends(require_user)):
    """Stream a reply from a role or a specific model, as server-sent events."""
    messages = [Message.system(payload.system)] if payload.system else []
    messages.append(Message.user(payload.prompt))
    request = ChatRequest(messages=messages, max_output_tokens=payload.maxOutputTokens)

    async def events():
        queue: asyncio.Queue[str | None] = asyncio.Queue()

        async def on_event(event):
            if event.kind in ("text", "reasoning"):
                await queue.put(_sse(event.kind, {"text": event.text}))

        async def on_fallback(next_label: str, error: LlmError):
            await queue.put(_sse("fallback", {"next": next_label, "reason": str(error)}))

        async def run():
            try:
                result = await gateway.chat(
                    request,
                    role=None if payload.modelId else (payload.role or "main"),
                    model_ref=payload.modelId,
                    purpose="playground",
                    on_event=on_event,
                    on_fallback=on_fallback,
                )
                await queue.put(
                    _sse(
                        "done",
                        {
                            "model": result.model,
                            "provider": result.provider_name,
                            "latencyMs": result.latency_ms,
                            "inputTokens": result.usage.input_tokens if result.usage else None,
                            "outputTokens": result.usage.output_tokens if result.usage else None,
                            "costUsd": result.cost_usd,
                            "finishReason": result.finish_reason,
                        },
                    )
                )
            except LlmError as error:
                await queue.put(_sse("error", {"kind": error.kind, "message": str(error)}))
            finally:
                await queue.put(None)

        task = asyncio.create_task(run())
        try:
            while (item := await queue.get()) is not None:
                yield item
        finally:
            task.cancel()  # client went away

    return StreamingResponse(events(), media_type="text/event-stream", headers={"Cache-Control": "no-store"})


@router.get("/usage")
def usage_summary(days: int = 30, _user: User = Depends(require_user), db: Session = Depends(get_db)):
    since = utcnow() - timedelta(days=max(1, min(days, 365)))
    rows = db.execute(
        select(
            LlmUsage.provider_name,
            LlmUsage.model_id,
            func.count().label("calls"),
            func.sum(case((LlmUsage.success.is_(True), 1), else_=0)).label("ok_calls"),
            func.coalesce(func.sum(LlmUsage.input_tokens), 0),
            func.coalesce(func.sum(LlmUsage.output_tokens), 0),
            func.sum(LlmUsage.cost_usd),
        )
        .where(LlmUsage.created_at >= since)
        .group_by(LlmUsage.provider_name, LlmUsage.model_id)
        .order_by(func.count().desc())
    ).all()
    return {
        "days": days,
        "models": [
            {
                "provider": r[0],
                "model": r[1],
                "calls": int(r[2]),
                "successfulCalls": int(r[3] or 0),
                "inputTokens": int(r[4]),
                "outputTokens": int(r[5]),
                "costUsd": round(float(r[6]), 6) if r[6] is not None else None,
            }
            for r in rows
        ],
    }
