"""'Test connection' for providers and capability probes for models.

Provider test: reach the server, list models (stored, disabled by default).
Model probe:   one reply, one streamed reply, one tool call, and the context window.
Each step reports ok/failed with a plain-language detail for the UI.
"""

from __future__ import annotations

import time
from dataclasses import asdict, dataclass

import httpx
from sqlalchemy.orm import Session

from app.db.models import LlmModel, LlmProvider, utcnow
from app.llm import adapters
from app.llm.adapters.base import Endpoint, http_client
from app.llm.errors import LlmError
from app.llm.gateway import Target, call_target
from app.llm.net import check_base_url_allowed
from app.llm.presets import get_preset
from app.llm.registry import endpoint_for, upsert_discovered_models
from app.llm.types import ChatRequest, Message, ToolSpec

PING_MAX_TOKENS = 512  # reasoning models spend tokens thinking before they answer

_PROBE_TOOL = ToolSpec(
    name="report_status",
    description="Report the current status.",
    parameters={
        "type": "object",
        "properties": {"status": {"type": "string", "enum": ["ready"]}},
        "required": ["status"],
    },
)

_HINTS = {
    "auth": "The API key was rejected. Check it, and that it has access to this model.",
    "not_found": "Not found. Check the base URL (it usually ends in /v1) and the model name.",
    "connection": "Couldn't connect. Is the server running and reachable from MPM? In Docker, use "
    "host.docker.internal instead of localhost for servers on your machine.",
    "timeout": "The server took too long to answer.",
    "rate_limit": "Rate limited by the provider. Wait a moment and try again.",
    "provider_unavailable": "The provider returned a server error. Try again later.",
    "blocked_url": "This address is not allowed.",
}


@dataclass
class Step:
    name: str
    ok: bool | None  # None = skipped
    detail: str = ""
    ms: int = 0


def _explain(error: LlmError) -> str:
    hint = _HINTS.get(error.kind)
    return f"{error}. {hint}" if hint else str(error)


def _target(endpoint: Endpoint, model: LlmModel) -> Target:
    return Target(
        model_ref=model.id, model_id=model.model_id, endpoint=endpoint, max_output_tokens=model.max_output_tokens
    )


async def _timed(name: str, coro) -> tuple[Step, object | None]:
    started = time.monotonic()
    try:
        value = await coro
        return Step(name, True, ms=int((time.monotonic() - started) * 1000)), value
    except LlmError as error:
        return Step(name, False, _explain(error), int((time.monotonic() - started) * 1000)), error


async def test_provider(db: Session, provider: LlmProvider) -> dict:
    endpoint = endpoint_for(db, provider)
    steps: list[Step] = []
    preset = get_preset(provider.preset)

    try:
        check_base_url_allowed(endpoint.base_url)
    except LlmError as error:
        steps.append(Step("Check address", False, _explain(error)))
        return _finish_provider_test(db, provider, steps, added=0)

    if preset is not None and preset.needs_api_key and not endpoint.api_key:
        steps.append(Step("API key", False, "This provider needs an API key."))
        return _finish_provider_test(db, provider, steps, added=0)

    added = 0
    if preset is None or preset.can_list_models:
        step, value = await _timed("List models", adapters.for_kind(endpoint.kind).list_models(endpoint))
        if step.ok:
            added = upsert_discovered_models(db, provider, value)  # type: ignore[arg-type]
            step.detail = f"{len(value)} models available" + (f", {added} new" if added else "")  # type: ignore[arg-type]
            if not value:
                step.detail += ". For local servers, download or load a model first."
        steps.append(step)
    else:
        steps.append(Step("List models", None, "This provider can't list models; add deployment/model names by hand."))

    enabled = [m for m in provider.models if m.enabled]
    if enabled:
        model = enabled[0]
        request = ChatRequest(messages=[Message.user("Reply with the single word: pong")], max_output_tokens=PING_MAX_TOKENS)
        step, value = await _timed(f"Reply from {model.model_id}", call_target(_target(endpoint, model), request))
        if step.ok:
            text = (value.content or value.reasoning or "").strip()  # type: ignore[union-attr]
            step.detail = f'Answered "{text[:60]}"' if text else "Answered with empty text"
        steps.append(step)
    elif any(s.ok for s in steps):
        steps.append(Step("Reply", None, "Enable a model to test a reply."))

    return _finish_provider_test(db, provider, steps, added=added)


def _finish_provider_test(db: Session, provider: LlmProvider, steps: list[Step], *, added: int) -> dict:
    failed = [s for s in steps if s.ok is False]
    provider.last_test_at = utcnow()
    provider.last_test_ok = not failed
    provider.last_test_error = failed[0].detail if failed else None
    db.commit()
    return {"ok": not failed, "steps": [asdict(s) for s in steps], "modelsAdded": added}


async def _ollama_context_window(endpoint: Endpoint, model_id: str) -> int | None:
    """Ollama reports the model's trained context length via its native /api/show."""
    root = endpoint.base_url[: -len("/v1")] if endpoint.base_url.endswith("/v1") else endpoint.base_url
    try:
        async with http_client(endpoint) as client:
            response = await client.post(f"{root}/api/show", json={"model": model_id})
        if response.status_code != 200:
            return None
        info = response.json().get("model_info") or {}
    except (httpx.HTTPError, ValueError):
        return None
    for key, value in info.items():
        if key.endswith(".context_length") and isinstance(value, int):
            return value
    return None


async def probe_model(db: Session, model: LlmModel) -> dict:
    provider = model.provider
    endpoint = endpoint_for(db, provider)
    target = _target(endpoint, model)
    steps: list[Step] = []

    ping = ChatRequest(messages=[Message.user("Reply with the single word: pong")], max_output_tokens=PING_MAX_TOKENS)
    step, value = await _timed("Reply", call_target(target, ping))
    if step.ok:
        text = (value.content or value.reasoning or "").strip()  # type: ignore[union-attr]
        step.detail = f'Answered "{text[:60]}"' + (f" in {step.ms} ms" if step.ms else "")
    steps.append(step)

    if step.ok:
        chunks: list[str] = []
        step, value = await _timed("Streaming", call_target(target, ping, on_event=lambda e: chunks.append(e.text)))
        model.supports_streaming = bool(step.ok)
        if step.ok:
            step.detail = f"{len(chunks)} chunks"
        steps.append(step)

        tool_request = ChatRequest(
            messages=[Message.user('Call the report_status tool with status "ready". Do not answer with text.')],
            tools=[_PROBE_TOOL],
            max_output_tokens=PING_MAX_TOKENS,
        )
        step, value = await _timed("Tool calling", call_target(target, tool_request))
        if step.ok:
            called = any(c.name == _PROBE_TOOL.name for c in value.tool_calls)  # type: ignore[union-attr]
            model.supports_tools = called
            step.ok = called
            step.detail = (
                "Native tool calls work"
                if called
                else "The model answered in text instead of calling the tool. MPM will use its text-based tool "
                "format for this model, which is less reliable."
            )
        elif isinstance(value, LlmError) and value.kind == "bad_request":
            model.supports_tools = False
            step.detail = "The server rejected tool definitions. MPM will use its text-based tool format."
        steps.append(step)

    if not model.context_window and provider.preset in ("ollama", "ollama-container"):
        window = await _ollama_context_window(endpoint, model.model_id)
        if window:
            model.context_window = window
            steps.append(Step("Context window", True, f"{window:,} tokens (from Ollama)"))

    failed = [s for s in steps if s.ok is False and s.name == "Reply"]
    model.last_probe_at = utcnow()
    model.last_probe_error = failed[0].detail if failed else None
    db.commit()
    return {"ok": not failed, "steps": [asdict(s) for s in steps]}
