"""Provider-neutral chat types used by the gateway and (from Phase 2) the agent loop."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Literal

Role = Literal["system", "user", "assistant", "tool"]


@dataclass
class ToolSpec:
    name: str
    description: str
    parameters: dict[str, Any]  # JSON Schema for the arguments object


@dataclass
class ToolCall:
    id: str
    name: str
    arguments: dict[str, Any]
    raw_arguments: str = ""
    # Set when the model produced arguments that are not a JSON object.
    arguments_error: str | None = None
    # Provider data that must go back with the call on later turns, as received: Gemini 3 puts the
    # call's thought signature in `extra_content` and rejects the next request without it.
    extra: dict[str, Any] | None = None


@dataclass
class Message:
    role: Role
    content: str | None = None
    tool_calls: list[ToolCall] = field(default_factory=list)
    tool_call_id: str | None = None  # for role == "tool"
    name: str | None = None  # tool name for role == "tool"
    # Assistant only: the model's earlier reasoning; adapters send it back when the request says so.
    reasoning: str | None = None

    @staticmethod
    def system(text: str) -> Message:
        return Message(role="system", content=text)

    @staticmethod
    def user(text: str) -> Message:
        return Message(role="user", content=text)


@dataclass
class Usage:
    # Every prompt token, cached or not; cache_read/cache_write say how many of them hit or filled the prompt cache.
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_tokens: int = 0
    cache_write_tokens: int = 0


@dataclass
class ChatResult:
    content: str
    tool_calls: list[ToolCall]
    finish_reason: str | None
    usage: Usage | None
    model: str
    # Text the model produced inside <think>...</think> or a reasoning field, kept apart
    # so JSON/edit parsing only sees the answer.
    reasoning: str | None = None
    latency_ms: int = 0
    provider_id: str | None = None
    provider_name: str | None = None
    cost_usd: float | None = None


@dataclass
class StreamEvent:
    """kind: 'text' (delta), 'reasoning' (delta), 'tool_call' (complete call), 'done' (result set)."""

    kind: Literal["text", "reasoning", "tool_call", "done"]
    text: str = ""
    tool_call: ToolCall | None = None
    result: ChatResult | None = None


@dataclass
class ChatRequest:
    messages: list[Message]
    tools: list[ToolSpec] = field(default_factory=list)
    temperature: float | None = None
    max_output_tokens: int | None = None
    # "auto" (default when tools are given), "required", or "none".
    tool_choice: str | None = None
    # none | minimal | low | medium | high; None leaves it to the provider.
    reasoning_effort: str | None = None
    # Send assistant messages' reasoning back (DeepSeek, GLM, Qwen and other thinking models need it
    # between tool calls). Set by the gateway from the model's settings.
    carry_reasoning: bool = False


_THINK_RE = re.compile(r"^\s*<think>(.*?)</think>\s*", re.DOTALL | re.IGNORECASE)


def split_reasoning(content: str) -> tuple[str, str | None]:
    """Separate a leading <think>…</think> block (Qwen3, DeepSeek-R1 and similar)."""
    match = _THINK_RE.match(content or "")
    if not match:
        return content or "", None
    return content[match.end() :], match.group(1).strip() or None
