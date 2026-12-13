"""OpenAI-compatible Chat Completions (OpenAI, Azure, Gemini, Groq, Ollama, vLLM, ...)."""

from __future__ import annotations

import json
import time
import uuid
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
from app.llm.types import ChatRequest, ChatResult, Message, StreamEvent, ToolCall, Usage, split_reasoning


def _headers(endpoint: Endpoint) -> dict[str, str]:
    headers = {"Content-Type": "application/json", **endpoint.headers}
    if endpoint.api_key:
        if endpoint.kind == "azure":
            headers["api-key"] = endpoint.api_key
        else:
            headers["Authorization"] = f"Bearer {endpoint.api_key}"
    return headers


def _chat_url(endpoint: Endpoint, model: str) -> str:
    if endpoint.kind == "azure":
        return (
            f"{endpoint.base_url}/openai/deployments/{model}/chat/completions?api-version={endpoint.azure_api_version}"
        )
    return f"{endpoint.base_url}/chat/completions"


# Reasoning sent back per assistant message is capped (keeping its end, where the conclusion is).
# The cut is deterministic, so the prompt prefix stays byte-identical between calls.
MAX_CARRIED_REASONING_CHARS = 16_000
REASONING_EFFORTS = ("none", "minimal", "low", "medium", "high")


def carried_reasoning(text: str) -> str:
    if len(text) <= MAX_CARRIED_REASONING_CHARS:
        return text
    return "…" + text[-MAX_CARRIED_REASONING_CHARS:]


def _extra(call: dict[str, Any]) -> dict[str, Any] | None:
    """A tool call's `extra_content` (Gemini 3: the thought signature), to be sent back unchanged."""
    extra = call.get("extra_content")
    return extra if isinstance(extra, dict) and extra else None


def _message_to_wire(message: Message, carry_reasoning: bool = False) -> dict[str, Any]:
    if message.role == "tool":
        return {"role": "tool", "tool_call_id": message.tool_call_id or "", "content": message.content or ""}
    wire: dict[str, Any] = {"role": message.role, "content": message.content}
    if carry_reasoning and message.role == "assistant" and message.reasoning:
        wire["reasoning_content"] = carried_reasoning(message.reasoning)
    if message.role == "assistant" and message.tool_calls:
        wire["tool_calls"] = [
            {
                "id": call.id,
                "type": "function",
                "function": {"name": call.name, "arguments": call.raw_arguments or json.dumps(call.arguments)},
                **({"extra_content": call.extra} if call.extra else {}),
            }
            for call in message.tool_calls
        ]
    elif wire["content"] is None:
        wire["content"] = ""
    return wire


def build_payload(endpoint: Endpoint, model: str, request: ChatRequest, *, stream: bool) -> dict[str, Any]:
    payload: dict[str, Any] = {"messages": [_message_to_wire(m, request.carry_reasoning) for m in request.messages]}
    if endpoint.kind != "azure":
        payload["model"] = model
    if request.temperature is not None:
        payload["temperature"] = request.temperature
    if request.max_output_tokens:
        payload[endpoint.max_tokens_param] = request.max_output_tokens
    if request.reasoning_effort in REASONING_EFFORTS:
        payload["reasoning_effort"] = request.reasoning_effort
    if request.tools:
        payload["tools"] = [
            {
                "type": "function",
                "function": {"name": t.name, "description": t.description, "parameters": t.parameters},
            }
            for t in request.tools
        ]
        payload["tool_choice"] = request.tool_choice or "auto"
    if stream:
        payload["stream"] = True
        if endpoint.stream_usage:
            payload["stream_options"] = {"include_usage": True}
    return payload


def _content_text(content: Any) -> str:
    if isinstance(content, list):
        return "".join(part.get("text", "") for part in content if isinstance(part, dict))
    return content if isinstance(content, str) else ""


def _usage(data: Any) -> Usage | None:
    if not isinstance(data, dict) or not data:
        return None
    details = data.get("prompt_tokens_details") or {}
    prompt, completion = int(data.get("prompt_tokens") or 0), int(data.get("completion_tokens") or 0)
    # Gemini leaves its thinking out of completion_tokens: it only shows in the total. It is billed as output.
    completion = max(completion, int(data.get("total_tokens") or 0) - prompt)
    return Usage(
        input_tokens=prompt,
        output_tokens=completion,
        cache_read_tokens=int(details.get("cached_tokens") or 0) if isinstance(details, dict) else 0,
    )


def _finish(content: str, reasoning: str | None) -> tuple[str, str | None]:
    answer, think = split_reasoning(content)
    return answer, reasoning or think


async def complete(endpoint: Endpoint, model: str, request: ChatRequest) -> ChatResult:
    started = time.monotonic()
    async with http_client(endpoint) as client:
        body = await send_json(
            client,
            endpoint,
            "POST",
            _chat_url(endpoint, model),
            _headers(endpoint),
            build_payload(endpoint, model, request, stream=False),
        )
    choices = body.get("choices") if isinstance(body, dict) else None
    if not choices:
        raise LlmError("invalid_response", "No choices in response.", provider=endpoint.provider_name)
    message = choices[0].get("message") or {}
    tool_calls = []
    for call in message.get("tool_calls") or []:
        parsed = parse_tool_arguments(
            call.get("id") or f"call_{uuid.uuid4().hex[:12]}",
            (call.get("function") or {}).get("name", ""),
            (call.get("function") or {}).get("arguments"),
        )
        parsed.extra = _extra(call)
        tool_calls.append(parsed)
    content, reasoning = _finish(_content_text(message.get("content")), message.get("reasoning_content"))
    return ChatResult(
        content=content,
        tool_calls=tool_calls,
        finish_reason=choices[0].get("finish_reason"),
        usage=_usage(body.get("usage")),
        model=model,
        reasoning=reasoning,
        latency_ms=int((time.monotonic() - started) * 1000),
    )


async def stream(endpoint: Endpoint, model: str, request: ChatRequest) -> AsyncIterator[StreamEvent]:
    started = time.monotonic()
    text_parts: list[str] = []
    reasoning_parts: list[str] = []
    pending_calls: dict[int, dict[str, str]] = {}
    finish_reason: str | None = None
    usage: Usage | None = None

    async with http_client(endpoint) as client:
        async with open_stream(
            client,
            endpoint,
            _chat_url(endpoint, model),
            _headers(endpoint),
            build_payload(endpoint, model, request, stream=True),
        ) as response:
            async for _event, data in iter_sse(response):
                if data.strip() == "[DONE]":
                    break
                try:
                    chunk = json.loads(data)
                except ValueError:
                    continue
                if isinstance(chunk, dict) and chunk.get("error"):
                    raise LlmError("provider_unavailable", str(chunk["error"])[:300], provider=endpoint.provider_name)
                usage = _usage(chunk.get("usage")) or usage
                for choice in chunk.get("choices") or []:
                    delta = choice.get("delta") or {}
                    if delta.get("reasoning_content"):
                        reasoning_parts.append(delta["reasoning_content"])
                        yield StreamEvent(kind="reasoning", text=delta["reasoning_content"])
                    text = _content_text(delta.get("content"))
                    if text:
                        text_parts.append(text)
                        yield StreamEvent(kind="text", text=text)
                    for call_delta in delta.get("tool_calls") or []:
                        index = int(call_delta.get("index") or 0)
                        slot = pending_calls.setdefault(index, {"id": "", "name": "", "arguments": ""})
                        slot["id"] = call_delta.get("id") or slot["id"]
                        slot["extra"] = _extra(call_delta) or slot.get("extra")
                        function = call_delta.get("function") or {}
                        slot["name"] = function.get("name") or slot["name"]
                        arguments = function.get("arguments")
                        if isinstance(arguments, dict):  # some servers send the whole object at once
                            slot["arguments"] = json.dumps(arguments)
                        elif arguments:
                            slot["arguments"] += arguments
                    finish_reason = choice.get("finish_reason") or finish_reason

    tool_calls: list[ToolCall] = []
    for index in sorted(pending_calls):
        slot = pending_calls[index]
        call = parse_tool_arguments(slot["id"] or f"call_{uuid.uuid4().hex[:12]}", slot["name"], slot["arguments"])
        call.extra = slot.get("extra")
        tool_calls.append(call)
        yield StreamEvent(kind="tool_call", tool_call=call)

    content, reasoning = _finish("".join(text_parts), "".join(reasoning_parts) or None)
    yield StreamEvent(
        kind="done",
        result=ChatResult(
            content=content,
            tool_calls=tool_calls,
            finish_reason=finish_reason,
            usage=usage,
            model=model,
            reasoning=reasoning,
            latency_ms=int((time.monotonic() - started) * 1000),
        ),
    )


async def list_models(endpoint: Endpoint) -> list[DiscoveredModel]:
    async with http_client(endpoint) as client:
        body = await send_json(client, endpoint, "GET", f"{endpoint.base_url}/models", _headers(endpoint))
    items = body.get("data") if isinstance(body, dict) else body
    if not isinstance(items, list):
        raise LlmError("invalid_response", "Model list has an unexpected shape.", provider=endpoint.provider_name)
    models: list[DiscoveredModel] = []
    for item in items:
        if not isinstance(item, dict) or not item.get("id"):
            continue
        model_id = str(item["id"])
        if endpoint.strip_model_prefix and model_id.startswith(endpoint.strip_model_prefix):
            model_id = model_id[len(endpoint.strip_model_prefix) :]
        top = item.get("top_provider") if isinstance(item.get("top_provider"), dict) else {}
        models.append(
            DiscoveredModel(
                model_id=model_id,
                display_name=item.get("name") or item.get("display_name"),
                # Groq: context_window; OpenRouter/Together: context_length; vLLM: max_model_len;
                # Mistral: max_context_length.
                context_window=first_int(
                    item, "context_window", "context_length", "max_model_len", "max_context_length", "max_input_tokens"
                ),
                max_output_tokens=first_int(item, "max_completion_tokens", "max_output_tokens")
                or first_int(top, "max_completion_tokens"),
            )
        )
    return models
