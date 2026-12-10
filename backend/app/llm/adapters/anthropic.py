"""Anthropic Messages API."""

from __future__ import annotations

import json
import time
from collections.abc import AsyncIterator
from typing import Any

from app.llm.adapters.base import (
    DiscoveredModel,
    Endpoint,
    first_int,
    http_client,
    iter_sse,
    open_stream,
    parse_tool_arguments,
    send_json,
)
from app.llm.errors import LlmError
from app.llm.types import ChatRequest, ChatResult, Message, StreamEvent, ToolCall, Usage

API_VERSION = "2023-06-01"
DEFAULT_MAX_TOKENS = 8192


def _headers(endpoint: Endpoint) -> dict[str, str]:
    headers = {"Content-Type": "application/json", "anthropic-version": API_VERSION, **endpoint.headers}
    if endpoint.api_key:
        headers["x-api-key"] = endpoint.api_key
    return headers


def _base(endpoint: Endpoint) -> str:
    base = endpoint.base_url
    return base if base.endswith("/v1") else f"{base}/v1"


def _to_wire(messages: list[Message]) -> tuple[str, list[dict[str, Any]]]:
    """Split out system text and convert to Anthropic content blocks.

    Tool results become `tool_result` blocks in a user turn, and consecutive turns
    with the same role are merged, because the API requires alternating roles.
    """
    system_parts: list[str] = []
    wire: list[dict[str, Any]] = []

    def append(role: str, blocks: list[dict[str, Any]]) -> None:
        if not blocks:
            return
        if wire and wire[-1]["role"] == role:
            wire[-1]["content"].extend(blocks)
        else:
            wire.append({"role": role, "content": list(blocks)})

    for message in messages:
        if message.role == "system":
            if message.content:
                system_parts.append(message.content)
        elif message.role == "tool":
            append(
                "user",
                [{"type": "tool_result", "tool_use_id": message.tool_call_id or "", "content": message.content or ""}],
            )
        elif message.role == "assistant":
            blocks: list[dict[str, Any]] = []
            if message.content:
                blocks.append({"type": "text", "text": message.content})
            for call in message.tool_calls:
                blocks.append({"type": "tool_use", "id": call.id, "name": call.name, "input": call.arguments})
            append("assistant", blocks)
        elif message.content:
            append("user", [{"type": "text", "text": message.content}])
    return "\n\n".join(system_parts), wire


def build_payload(model: str, request: ChatRequest, *, stream: bool) -> dict[str, Any]:
    system, messages = _to_wire(request.messages)
    payload: dict[str, Any] = {
        "model": model,
        "messages": messages,
        "max_tokens": request.max_output_tokens or DEFAULT_MAX_TOKENS,
    }
    # Prompt caching: Anthropic only caches up to explicit breakpoints. Mark the end of the
    # stable prefix (tools, then system) and the newest message, so each turn reuses everything
    # before it (cached input is ~10x cheaper). Prefixes under the model's minimum just aren't cached.
    cache = {"type": "ephemeral"}
    if system:
        payload["system"] = [{"type": "text", "text": system, "cache_control": cache}]
    if request.temperature is not None:
        payload["temperature"] = request.temperature
    if request.tools:
        payload["tools"] = [{"name": t.name, "description": t.description, "input_schema": t.parameters} for t in request.tools]
        payload["tools"][-1]["cache_control"] = cache
        choice = request.tool_choice or "auto"
        payload["tool_choice"] = {"type": "any" if choice == "required" else choice}
    if messages and messages[-1]["content"]:
        last_block = messages[-1]["content"][-1]
        if last_block.get("type") in ("text", "tool_result", "tool_use"):
            messages[-1]["content"][-1] = {**last_block, "cache_control": cache}
    if stream:
        payload["stream"] = True
    return payload


def _usage(data: Any, usage: Usage | None = None) -> Usage | None:
    if not isinstance(data, dict):
        return usage
    usage = usage or Usage()
    usage.cache_read_tokens = int(data.get("cache_read_input_tokens") or usage.cache_read_tokens or 0)
    usage.cache_write_tokens = int(data.get("cache_creation_input_tokens") or usage.cache_write_tokens or 0)
    if data.get("input_tokens") is not None:
        # Anthropic's input_tokens leaves out cached tokens; Usage.input_tokens counts the whole prompt (like OpenAI).
        usage.input_tokens = int(data.get("input_tokens") or 0) + usage.cache_read_tokens + usage.cache_write_tokens
    if data.get("output_tokens") is not None:
        usage.output_tokens = int(data.get("output_tokens") or 0)
    return usage


async def complete(endpoint: Endpoint, model: str, request: ChatRequest) -> ChatResult:
    started = time.monotonic()
    async with http_client(endpoint) as client:
        body = await send_json(
            client,
            endpoint,
            "POST",
            f"{_base(endpoint)}/messages",
            _headers(endpoint),
            build_payload(model, request, stream=False),
        )
    if not isinstance(body, dict) or not isinstance(body.get("content"), list):
        raise LlmError("invalid_response", "Missing content in response.", provider=endpoint.provider_name)
    text_parts: list[str] = []
    reasoning_parts: list[str] = []
    tool_calls: list[ToolCall] = []
    for block in body["content"]:
        kind = block.get("type")
        if kind == "text":
            text_parts.append(block.get("text", ""))
        elif kind == "thinking":
            reasoning_parts.append(block.get("thinking", ""))
        elif kind == "tool_use":
            tool_calls.append(parse_tool_arguments(block.get("id", ""), block.get("name", ""), block.get("input") or {}))
    return ChatResult(
        content="".join(text_parts),
        tool_calls=tool_calls,
        finish_reason=body.get("stop_reason"),
        usage=_usage(body.get("usage")),
        model=model,
        reasoning="".join(reasoning_parts) or None,
        latency_ms=int((time.monotonic() - started) * 1000),
    )


async def stream(endpoint: Endpoint, model: str, request: ChatRequest) -> AsyncIterator[StreamEvent]:
    started = time.monotonic()
    text_parts: list[str] = []
    reasoning_parts: list[str] = []
    blocks: dict[int, dict[str, str]] = {}
    tool_calls: list[ToolCall] = []
    usage: Usage | None = None
    stop_reason: str | None = None

    async with http_client(endpoint) as client:
        async with open_stream(
            client, endpoint, f"{_base(endpoint)}/messages", _headers(endpoint), build_payload(model, request, stream=True)
        ) as response:
            async for event, data in iter_sse(response):
                try:
                    payload = json.loads(data)
                except ValueError:
                    continue
                kind = event or payload.get("type")
                if kind == "error":
                    error = payload.get("error") or {}
                    error_type = str(error.get("type") or "")
                    raise LlmError(
                        "provider_unavailable" if error_type in ("overloaded_error", "api_error") else "bad_request",
                        str(error.get("message") or error)[:300],
                        provider=endpoint.provider_name,
                    )
                if kind == "message_start":
                    usage = _usage((payload.get("message") or {}).get("usage"), usage)
                elif kind == "content_block_start":
                    block = payload.get("content_block") or {}
                    blocks[int(payload.get("index") or 0)] = {
                        "type": block.get("type", ""),
                        "id": block.get("id", ""),
                        "name": block.get("name", ""),
                        "json": "",
                    }
                elif kind == "content_block_delta":
                    delta = payload.get("delta") or {}
                    slot = blocks.setdefault(int(payload.get("index") or 0), {"type": "", "id": "", "name": "", "json": ""})
                    if delta.get("type") == "text_delta":
                        text_parts.append(delta.get("text", ""))
                        yield StreamEvent(kind="text", text=delta.get("text", ""))
                    elif delta.get("type") == "thinking_delta":
                        reasoning_parts.append(delta.get("thinking", ""))
                        yield StreamEvent(kind="reasoning", text=delta.get("thinking", ""))
                    elif delta.get("type") == "input_json_delta":
                        slot["json"] += delta.get("partial_json", "")
                elif kind == "content_block_stop":
                    slot = blocks.get(int(payload.get("index") or 0))
                    if slot and slot["type"] == "tool_use":
                        call = parse_tool_arguments(slot["id"], slot["name"], slot["json"] or "{}")
                        tool_calls.append(call)
                        yield StreamEvent(kind="tool_call", tool_call=call)
                elif kind == "message_delta":
                    stop_reason = (payload.get("delta") or {}).get("stop_reason") or stop_reason
                    usage = _usage(payload.get("usage"), usage)
                elif kind == "message_stop":
                    break

    yield StreamEvent(
        kind="done",
        result=ChatResult(
            content="".join(text_parts),
            tool_calls=tool_calls,
            finish_reason=stop_reason,
            usage=usage,
            model=model,
            reasoning="".join(reasoning_parts) or None,
            latency_ms=int((time.monotonic() - started) * 1000),
        ),
    )


async def list_models(endpoint: Endpoint) -> list[DiscoveredModel]:
    models: list[DiscoveredModel] = []
    after: str | None = None
    async with http_client(endpoint) as client:
        for _page in range(20):
            url = f"{_base(endpoint)}/models?limit=100" + (f"&after_id={after}" if after else "")
            body = await send_json(client, endpoint, "GET", url, _headers(endpoint))
            for item in body.get("data") or []:
                if isinstance(item, dict) and item.get("id"):
                    models.append(
                        DiscoveredModel(
                            model_id=item["id"],
                            display_name=item.get("display_name"),
                            context_window=first_int(item, "max_input_tokens", "context_window"),
                            max_output_tokens=first_int(item, "max_tokens", "max_output_tokens"),
                        )
                    )
            if not body.get("has_more") or not body.get("last_id"):
                break
            after = body["last_id"]
    return models
