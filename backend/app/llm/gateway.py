"""The single entry point for LLM calls.

    result = await gateway.chat(ChatRequest(messages=[...], tools=[...]), role="main", purpose="agent")

- Resolves a role ("main", "fast", "reviewer") to its model chain, or uses one explicit model.
- Retries transient failures (rate limit, timeout, 5xx, connection) with backoff,
  then falls back to the next model in the chain for anything it can't fix by retrying.
- Streams through `on_event` when given. Once text has been streamed to the user,
  a failure can't be retried invisibly, so it is raised instead of falling back.
- Records every attempt in llm_usage (tokens, cost, latency, outcome).
"""

from __future__ import annotations

import asyncio
import inspect
import random
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field, replace

from app.db.models import LlmUsage
from app.db.session import session_scope
from app.llm import adapters
from app.llm.adapters.anthropic import DEFAULT_MAX_TOKENS as ANTHROPIC_DEFAULT_MAX_TOKENS
from app.llm.adapters.base import Endpoint
from app.llm.errors import LlmError
from app.llm.registry import resolve_model, resolve_role_chain
from app.llm.types import ChatRequest, ChatResult, StreamEvent

EventHandler = Callable[[StreamEvent], "Awaitable[None] | None"]
FallbackHandler = Callable[[str, LlmError], "Awaitable[None] | None"]

DEFAULT_ATTEMPTS_PER_MODEL = 3
BACKOFF_BASE_SECONDS = 0.8
BACKOFF_MAX_SECONDS = 8.0
# Prompt-cache pricing relative to the input price: reads are ~0.1x at Anthropic and on recent OpenAI models (older
# OpenAI models: 0.5x, so this slightly under-counts them); writes are 1.25x at Anthropic (OpenAI reports none).
CACHE_READ_PRICE_FACTOR = 0.1
CACHE_WRITE_PRICE_FACTOR = 1.25


@dataclass
class Target:
    """A model ready to call, detached from the DB session."""

    model_ref: str
    model_id: str
    endpoint: Endpoint
    max_output_tokens: int | None = None
    input_price_per_mtok: float | None = None
    output_price_per_mtok: float | None = None
    reasoning_effort: str | None = None
    carry_reasoning: bool | None = None

    @property
    def label(self) -> str:
        return f"{self.endpoint.provider_name}/{self.model_id}"


@dataclass
class AttemptRecord:
    target: str
    attempt: int
    error_kind: str
    message: str


class NoModelConfigured(LlmError):
    def __init__(self, role: str):
        super().__init__(
            "not_found",
            f"No model is assigned to the '{role}' role. Add a provider and assign models in Settings → Models.",
        )


class AllModelsFailed(LlmError):
    def __init__(self, attempts: list[AttemptRecord]):
        last = attempts[-1]
        super().__init__(last.error_kind, f"all models failed; last: {last.target}: {last.message}")  # type: ignore[arg-type]
        self.attempts = attempts


@dataclass
class _StreamState:
    emitted: bool = False
    tool_calls: list = field(default_factory=list)


def _backoff(attempt: int) -> float:
    return min(BACKOFF_MAX_SECONDS, BACKOFF_BASE_SECONDS * 2 ** (attempt - 1) + random.uniform(0, 0.35))


def load_targets(*, role: str | None = None, model_ref: str | None = None) -> list[Target]:
    with session_scope() as db:
        if model_ref:
            entry = resolve_model(db, model_ref)
            entries = [entry] if entry else []
        else:
            entries = resolve_role_chain(db, role or "main")
            if not entries and role in ("fast", "reviewer"):
                entries = resolve_role_chain(db, "main")  # no model of its own: use the main chain
        return [
            Target(
                model_ref=e.model.id,
                model_id=e.model.model_id,
                endpoint=e.endpoint,
                max_output_tokens=e.model.max_output_tokens,
                input_price_per_mtok=e.model.input_price_per_mtok,
                output_price_per_mtok=e.model.output_price_per_mtok,
                reasoning_effort=e.model.reasoning_effort,
                carry_reasoning=e.model.carry_reasoning,
            )
            for e in entries
        ]


def _cost(target: Target, result: ChatResult) -> float | None:
    if not result.usage or (target.input_price_per_mtok is None and target.output_price_per_mtok is None):
        return None
    usage = result.usage
    price_in = (target.input_price_per_mtok or 0) / 1_000_000
    cached = min(usage.cache_read_tokens, usage.input_tokens)
    written = min(usage.cache_write_tokens, usage.input_tokens - cached)
    uncached = usage.input_tokens - cached - written
    return round(
        uncached * price_in
        + cached * price_in * CACHE_READ_PRICE_FACTOR
        + written * price_in * CACHE_WRITE_PRICE_FACTOR
        + usage.output_tokens * (target.output_price_per_mtok or 0) / 1_000_000,
        6,
    )


def _record_usage(
    target: Target,
    *,
    role: str | None,
    purpose: str | None,
    result: ChatResult | None,
    error: LlmError | None,
    latency_ms: int,
) -> None:
    try:
        with session_scope() as db:
            db.add(
                LlmUsage(
                    provider_id=target.endpoint.provider_id,
                    provider_name=target.endpoint.provider_name,
                    model_id=target.model_id,
                    role=role,
                    purpose=purpose,
                    input_tokens=result.usage.input_tokens if result and result.usage else 0,
                    output_tokens=result.usage.output_tokens if result and result.usage else 0,
                    cost_usd=result.cost_usd if result else None,
                    latency_ms=latency_ms,
                    success=error is None,
                    error_kind=error.kind if error else None,
                )
            )
    except Exception:  # noqa: BLE001 - usage accounting must never break a call
        pass


async def _maybe_await(value) -> None:
    if inspect.isawaitable(value):
        await value


def carries_reasoning(target: Target) -> bool:
    return reasoning_carried(target.carry_reasoning, target.endpoint.kind, target.endpoint.base_url)


def reasoning_carried(setting: bool | None, kind: str, base_url: str) -> bool:
    """Whether to send a model's earlier reasoning back. Auto (None): yes for OpenAI-compatible servers
    (DeepSeek, GLM, Qwen/vLLM, OpenRouter... use reasoning_content), no for OpenAI itself and Azure,
    which keep reasoning server-side and may reject the field, and no for Anthropic (thinking blocks
    need signatures; MPM doesn't turn extended thinking on)."""
    if setting is not None:
        return setting and kind != "anthropic"
    return kind == "openai" and "api.openai.com" not in (base_url or "")


def _effective_request(target: Target, request: ChatRequest) -> ChatRequest:
    """Apply the model's settings: output limit (Anthropic always needs one), reasoning effort and carry-over."""
    limit = request.max_output_tokens
    model_max = target.max_output_tokens
    if limit is None and target.endpoint.kind == "anthropic":
        limit = min(ANTHROPIC_DEFAULT_MAX_TOKENS, model_max or ANTHROPIC_DEFAULT_MAX_TOKENS)
    if limit and model_max and limit > model_max:
        limit = model_max
    effort = request.reasoning_effort or target.reasoning_effort
    carry = carries_reasoning(target)
    if (limit, effort, carry) == (request.max_output_tokens, request.reasoning_effort, request.carry_reasoning):
        return request
    return replace(request, max_output_tokens=limit, reasoning_effort=effort, carry_reasoning=carry)


async def call_target(
    target: Target, request: ChatRequest, *, on_event: EventHandler | None = None, state: _StreamState | None = None
) -> ChatResult:
    """One attempt against one model, no retries."""
    adapter = adapters.for_kind(target.endpoint.kind)
    effective = _effective_request(target, request)
    if on_event is None:
        result = await adapter.complete(target.endpoint, target.model_id, effective)
    else:
        result = None
        async for event in adapter.stream(target.endpoint, target.model_id, effective):
            if event.kind == "done":
                result = event.result
                continue
            if state is not None and event.kind in ("text", "tool_call"):
                state.emitted = True
            await _maybe_await(on_event(event))
        if result is None:
            raise LlmError("invalid_response", "Stream ended without a result.", provider=target.endpoint.provider_name)
    result.provider_id = target.endpoint.provider_id
    result.provider_name = target.endpoint.provider_name
    result.cost_usd = _cost(target, result)
    return result


async def chat(
    request: ChatRequest,
    *,
    role: str | None = "main",
    model_ref: str | None = None,
    purpose: str | None = None,
    on_event: EventHandler | None = None,
    on_fallback: FallbackHandler | None = None,
    attempts_per_model: int = DEFAULT_ATTEMPTS_PER_MODEL,
) -> ChatResult:
    targets = await asyncio.to_thread(load_targets, role=role, model_ref=model_ref)
    if not targets:
        if model_ref:
            raise LlmError("not_found", f"Model {model_ref} does not exist.")
        raise NoModelConfigured(role or "main")

    attempts: list[AttemptRecord] = []
    for index, target in enumerate(targets):
        for attempt in range(1, attempts_per_model + 1):
            state = _StreamState()
            loop = asyncio.get_running_loop()
            started = loop.time()
            try:
                result = await call_target(target, request, on_event=on_event, state=state)
            except LlmError as error:
                latency = int((loop.time() - started) * 1000)
                await asyncio.to_thread(
                    _record_usage, target, role=role, purpose=purpose, result=None, error=error, latency_ms=latency
                )
                attempts.append(AttemptRecord(target.label, attempt, error.kind, error.detail or str(error)))
                if state.emitted:
                    raise  # partial output already shown; a silent retry would duplicate it
                if error.transient and attempt < attempts_per_model:
                    await asyncio.sleep(_backoff(attempt))
                    continue
                break
            await asyncio.to_thread(
                _record_usage, target, role=role, purpose=purpose, result=result, error=None, latency_ms=result.latency_ms
            )
            return result
        if index + 1 < len(targets) and on_fallback is not None:
            await _maybe_await(on_fallback(targets[index + 1].label, LlmError(attempts[-1].error_kind)))  # type: ignore[arg-type]

    raise AllModelsFailed(attempts)

