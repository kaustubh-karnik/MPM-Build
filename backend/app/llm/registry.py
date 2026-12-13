"""Database side of the LLM layer: providers, models, roles, and building call endpoints."""

from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from app.core.secret_store import delete_secret, get_secret, set_secret
from app.db.models import LlmModel, LlmProvider, LlmRoleAssignment
from app.llm.adapters.base import DEFAULT_TIMEOUT_SECONDS, DiscoveredModel, Endpoint
from app.llm.presets import get_preset

ROLES = ("main", "fast", "reviewer")
MAX_CHAIN_LENGTH = 5


def api_key_secret_name(provider_id: str) -> str:
    return f"llm_provider:{provider_id}:api_key"


def set_api_key(db: Session, provider: LlmProvider, api_key: str | None) -> None:
    """None leaves the key unchanged; an empty string removes it."""
    if api_key is None:
        return
    if api_key.strip():
        set_secret(db, api_key_secret_name(provider.id), api_key.strip())
    else:
        delete_secret(db, api_key_secret_name(provider.id))


def endpoint_for(db: Session, provider: LlmProvider) -> Endpoint:
    preset = get_preset(provider.preset)
    settings = provider.settings or {}
    headers = dict(preset.default_headers) if preset else {}
    headers.update({str(k): str(v) for k, v in (settings.get("headers") or {}).items()})
    return Endpoint(
        provider_id=provider.id,
        provider_name=provider.name,
        kind=provider.kind,
        base_url=provider.base_url.rstrip("/"),
        api_key=get_secret(db, api_key_secret_name(provider.id)),
        headers=headers,
        max_tokens_param=str(
            settings.get("max_tokens_param") or (preset.max_tokens_param if preset else "max_tokens")
        ),
        stream_usage=bool(settings.get("stream_usage", preset.stream_usage if preset else False)),
        strip_model_prefix=preset.strip_model_prefix if preset else "",
        azure_api_version=str(settings.get("azure_api_version") or "2024-10-21"),
        timeout_seconds=float(settings.get("timeout_seconds") or DEFAULT_TIMEOUT_SECONDS),
    )


def upsert_discovered_models(db: Session, provider: LlmProvider, discovered: list[DiscoveredModel]) -> int:
    """Add newly listed models (disabled by default) and refresh metadata; returns the count added."""
    existing = {model.model_id: model for model in provider.models}
    added = 0
    for item in discovered:
        model = existing.get(item.model_id)
        if model is None:
            model = LlmModel(provider_id=provider.id, model_id=item.model_id, source="discovered", enabled=False)
            db.add(model)
            provider.models.append(model)
            existing[item.model_id] = model
            added += 1
        model.display_name = item.display_name or model.display_name
        # Don't overwrite values the user edited by hand.
        if item.context_window and not model.context_window:
            model.context_window = item.context_window
        if item.max_output_tokens and not model.max_output_tokens:
            model.max_output_tokens = item.max_output_tokens
    return added


@dataclass
class ChainEntry:
    model: LlmModel
    endpoint: Endpoint


def resolve_model(db: Session, model_ref: str) -> ChainEntry | None:
    model = db.get(LlmModel, model_ref)
    if model is None:
        return None
    return ChainEntry(model=model, endpoint=endpoint_for(db, model.provider))


def resolve_role_chain(db: Session, role: str) -> list[ChainEntry]:
    """Enabled models for a role in order. Disabled providers/models are skipped."""
    assignments = db.scalars(
        select(LlmRoleAssignment).where(LlmRoleAssignment.role == role).order_by(LlmRoleAssignment.position)
    ).all()
    chain: list[ChainEntry] = []
    for assignment in assignments:
        model = assignment.model
        if model and model.enabled and model.provider.enabled:
            chain.append(ChainEntry(model=model, endpoint=endpoint_for(db, model.provider)))
    return chain


def set_role_chain(db: Session, role: str, model_refs: list[str]) -> None:
    if role not in ROLES:
        raise ValueError(f"Unknown role '{role}'. Expected one of: {', '.join(ROLES)}.")
    if len(model_refs) > MAX_CHAIN_LENGTH:
        raise ValueError(f"A role can have at most {MAX_CHAIN_LENGTH} models (1 primary + fallbacks).")
    if len(set(model_refs)) != len(model_refs):
        raise ValueError("The same model is listed twice.")
    for ref in model_refs:
        model = db.get(LlmModel, ref)
        if model is None:
            raise ValueError(f"Model {ref} does not exist.")
        if not model.enabled:
            raise ValueError(f"Enable {model.model_id} before assigning it to a role.")
    db.execute(delete(LlmRoleAssignment).where(LlmRoleAssignment.role == role))
    db.flush()
    for position, ref in enumerate(model_refs):
        db.add(LlmRoleAssignment(role=role, position=position, model_ref=ref))


def role_chains(db: Session) -> dict[str, list[LlmRoleAssignment]]:
    result: dict[str, list[LlmRoleAssignment]] = {role: [] for role in ROLES}
    for assignment in db.scalars(select(LlmRoleAssignment).order_by(LlmRoleAssignment.position)):
        result.setdefault(assignment.role, []).append(assignment)
    return result
