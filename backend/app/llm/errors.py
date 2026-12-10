"""One error type for every provider failure, classified so callers can decide what to do.

Ported from the v0.1 `_classify_llm_exception` logic, but based on HTTP status and
exception type instead of substring guesses (the old `"5" in message` check matched
almost anything).
"""

from __future__ import annotations

from typing import Literal

import httpx

ErrorKind = Literal[
    "auth",  # bad/missing key or no access -> try next model, don't retry
    "not_found",  # unknown model or wrong base URL
    "rate_limit",  # 429 -> back off and retry
    "timeout",  # -> retry
    "connection",  # can't reach server -> retry, then next model
    "provider_unavailable",  # 5xx / overloaded -> retry
    "context_length",  # prompt too long for this model -> next model (may be larger)
    "bad_request",  # request rejected (often: model lacks a feature such as tools)
    "invalid_response",  # unparseable/empty answer
    "blocked_url",  # base URL refused by our own SSRF guard
]

TRANSIENT_KINDS: frozenset[str] = frozenset({"rate_limit", "timeout", "connection", "provider_unavailable"})

# Human-readable label included in the error message shown to users.
_LABELS = {
    "auth": "authentication failed",
    "not_found": "not found",
    "rate_limit": "rate limit (HTTP 429)",
    "timeout": "timeout",
    "connection": "connection error",
    "provider_unavailable": "provider unavailable (HTTP 5xx)",
    "context_length": "context length exceeded",
    "bad_request": "bad request",
    "invalid_response": "invalid response",
    "blocked_url": "blocked URL",
}


class LlmError(RuntimeError):
    def __init__(self, kind: ErrorKind, detail: str = "", *, status_code: int | None = None, provider: str = ""):
        self.kind = kind
        self.detail = detail
        self.status_code = status_code
        self.provider = provider
        prefix = f"{provider}: " if provider else ""
        super().__init__(f"{prefix}{_LABELS[kind]}" + (f" - {detail}" if detail else ""))

    @property
    def transient(self) -> bool:
        return self.kind in TRANSIENT_KINDS


_CONTEXT_MARKERS = (
    "context length",
    "context_length",
    "maximum context",
    "context window",
    "too many tokens",
    "prompt is too long",
    "input is too long",
    "reduce the length",
)


def classify_http_error(status: int, body_text: str) -> ErrorKind:
    lowered = (body_text or "").lower()
    if status in (401, 403):
        return "auth"
    if status == 404:
        return "not_found"
    if status == 429:
        return "rate_limit"
    if status in (408, 504):
        return "timeout"
    if status >= 500 or status == 529:
        return "provider_unavailable"
    if any(marker in lowered for marker in _CONTEXT_MARKERS):
        return "context_length"
    return "bad_request"


def from_httpx_exception(exc: Exception, provider: str = "") -> LlmError:
    if isinstance(exc, httpx.TimeoutException):
        return LlmError("timeout", type(exc).__name__, provider=provider)
    if isinstance(exc, (httpx.ConnectError, httpx.NetworkError, httpx.RemoteProtocolError)):
        return LlmError("connection", type(exc).__name__, provider=provider)
    return LlmError("connection", f"{type(exc).__name__}: {exc}", provider=provider)


def redact(text: str, secrets: list[str | None]) -> str:
    """Remove secret values that a provider may echo back in an error body."""
    for secret in secrets:
        if secret and len(secret) >= 6:
            text = text.replace(secret, "***")
    return text
