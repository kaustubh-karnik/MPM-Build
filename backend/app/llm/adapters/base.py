from __future__ import annotations

import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from typing import Any

import httpx

from app.llm.errors import LlmError, classify_http_error, from_httpx_exception, redact
from app.llm.types import ToolCall

DEFAULT_TIMEOUT_SECONDS = 300.0  # local models on CPU can be slow
CONNECT_TIMEOUT_SECONDS = 15.0

# Tests replace this with an httpx.MockTransport.
_transport_override: httpx.AsyncBaseTransport | None = None


def set_transport_override(transport: httpx.AsyncBaseTransport | None) -> None:
    global _transport_override
    _transport_override = transport


@dataclass
class Endpoint:
    """Everything needed to call one provider. Built from the DB at call time."""

    provider_id: str
    provider_name: str
    kind: str  # openai | azure | anthropic
    base_url: str
    api_key: str | None = None
    headers: dict[str, str] = field(default_factory=dict)
    max_tokens_param: str = "max_tokens"
    stream_usage: bool = True
    strip_model_prefix: str = ""
    azure_api_version: str = "2024-10-21"
    timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS


@dataclass
class DiscoveredModel:
    model_id: str
    display_name: str | None = None
    context_window: int | None = None
    max_output_tokens: int | None = None


@asynccontextmanager
async def http_client(endpoint: Endpoint) -> AsyncIterator[httpx.AsyncClient]:
    timeout = httpx.Timeout(endpoint.timeout_seconds, connect=CONNECT_TIMEOUT_SECONDS)
    async with httpx.AsyncClient(timeout=timeout, transport=_transport_override, follow_redirects=False) as client:
        yield client


def error_from_response(endpoint: Endpoint, status: int, body: str) -> LlmError:
    detail = redact(_error_detail(body), [endpoint.api_key])[:400]
    return LlmError(classify_http_error(status, body), detail, status_code=status, provider=endpoint.provider_name)


def _error_detail(body: str) -> str:
    try:
        data = json.loads(body)
    except (ValueError, TypeError):
        return (body or "").strip()
    error = data.get("error") if isinstance(data, dict) else None
    if isinstance(error, dict):
        return str(error.get("message") or error)
    if isinstance(error, str):
        return error
    if isinstance(data, dict) and data.get("message"):
        return str(data["message"])
    return (body or "").strip()


async def send_json(
    client: httpx.AsyncClient, endpoint: Endpoint, method: str, url: str, headers: dict, payload: Any = None
) -> Any:
    try:
        response = await client.request(method, url, headers=headers, json=payload)
    except httpx.HTTPError as exc:
        raise from_httpx_exception(exc, endpoint.provider_name) from exc
    if response.status_code >= 400:
        raise error_from_response(endpoint, response.status_code, response.text)
    try:
        return response.json()
    except ValueError as exc:
        raise LlmError(
            "invalid_response", "Response was not JSON; check the base URL.", provider=endpoint.provider_name
        ) from exc


@asynccontextmanager
async def open_stream(client: httpx.AsyncClient, endpoint: Endpoint, url: str, headers: dict, payload: Any):
    try:
        async with client.stream("POST", url, headers=headers, json=payload) as response:
            if response.status_code >= 400:
                body = (await response.aread()).decode("utf-8", "replace")
                raise error_from_response(endpoint, response.status_code, body)
            yield response
    except httpx.HTTPError as exc:
        raise from_httpx_exception(exc, endpoint.provider_name) from exc


async def iter_sse(response: httpx.Response) -> AsyncIterator[tuple[str | None, str]]:
    """Yield (event, data) pairs from a server-sent-events body."""
    event: str | None = None
    data_lines: list[str] = []
    async for line in response.aiter_lines():
        if line == "":
            if data_lines:
                yield event, "\n".join(data_lines)
            event, data_lines = None, []
            continue
        if line.startswith(":"):
            continue
        name, _, value = line.partition(":")
        value = value[1:] if value.startswith(" ") else value
        if name == "event":
            event = value
        elif name == "data":
            data_lines.append(value)
    if data_lines:
        yield event, "\n".join(data_lines)


def parse_tool_arguments(call_id: str, name: str, raw: Any) -> ToolCall:
    if isinstance(raw, dict):
        return ToolCall(id=call_id, name=name, arguments=raw, raw_arguments=json.dumps(raw))
    text = raw if isinstance(raw, str) else ""
    if not text.strip():
        return ToolCall(id=call_id, name=name, arguments={}, raw_arguments=text)
    try:
        value = json.loads(text)
    except ValueError as exc:
        return ToolCall(id=call_id, name=name, arguments={}, raw_arguments=text, arguments_error=str(exc))
    if not isinstance(value, dict):
        return ToolCall(
            id=call_id, name=name, arguments={}, raw_arguments=text, arguments_error="arguments must be a JSON object"
        )
    return ToolCall(id=call_id, name=name, arguments=value, raw_arguments=text)


def first_int(data: dict, *keys: str) -> int | None:
    for key in keys:
        value = data.get(key)
        if isinstance(value, (int, float)) and value > 0:
            return int(value)
    return None
