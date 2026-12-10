"""A scriptable fake for OpenAI-compatible and Anthropic endpoints (httpx.MockTransport)."""

from __future__ import annotations

import json
from collections.abc import Callable

import httpx

Handler = Callable[[httpx.Request, dict], httpx.Response]


def sse(events: list[tuple[str | None, object]]) -> bytes:
    out = []
    for event, data in events:
        payload = data if isinstance(data, str) else json.dumps(data)
        out.append((f"event: {event}\n" if event else "") + f"data: {payload}\n\n")
    return "".join(out).encode()


def openai_reply(text: str = "pong", *, tool_calls: list[dict] | None = None, usage=(12, 3)) -> dict:
    message: dict = {"role": "assistant", "content": text}
    if tool_calls:
        message["tool_calls"] = tool_calls
    return {
        "choices": [{"index": 0, "message": message, "finish_reason": "tool_calls" if tool_calls else "stop"}],
        "usage": {"prompt_tokens": usage[0], "completion_tokens": usage[1]},
    }


def openai_stream(text_chunks: list[str], *, usage=(10, 4)) -> bytes:
    events: list[tuple[str | None, object]] = [
        (None, {"choices": [{"index": 0, "delta": {"content": chunk}}]}) for chunk in text_chunks
    ]
    events.append((None, {"choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}]}))
    events.append((None, {"choices": [], "usage": {"prompt_tokens": usage[0], "completion_tokens": usage[1]}}))
    events.append((None, "[DONE]"))
    return sse(events)


class FakeProvider:
    """Records requests; `routes` maps (method, path suffix) to a handler or a queue of handlers."""

    def __init__(self) -> None:
        self.requests: list[tuple[httpx.Request, dict]] = []
        self.routes: dict[tuple[str, str], list[Handler] | Handler] = {}

    def on(self, method: str, path_suffix: str, *handlers: Handler) -> FakeProvider:
        self.routes[(method, path_suffix)] = list(handlers) if len(handlers) > 1 else handlers[0]
        return self

    def json(self, method: str, path_suffix: str, body: object, status: int = 200) -> FakeProvider:
        return self.on(method, path_suffix, lambda _r, _b: httpx.Response(status, json=body))

    def transport(self) -> httpx.MockTransport:
        def handle(request: httpx.Request) -> httpx.Response:
            body = json.loads(request.content) if request.content else {}
            self.requests.append((request, body))
            for (method, suffix), handler in self.routes.items():
                if request.method == method and request.url.path.endswith(suffix):
                    if isinstance(handler, list):
                        current = handler.pop(0) if len(handler) > 1 else handler[0]
                        return current(request, body)
                    return handler(request, body)
            return httpx.Response(404, json={"error": {"message": f"no fake route for {request.url.path}"}})

        return httpx.MockTransport(handle)
