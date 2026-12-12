"""Gemini 3 thought signatures: a tool call's `extra_content` is kept and sent back on later turns.

Without it Gemini answers the next request with 400 "Function call is missing a thought_signature".
"""

from __future__ import annotations

import asyncio

import httpx
import pytest

from app.llm.adapters import openai_compat
from app.llm.adapters.base import Endpoint, set_transport_override
from app.llm.types import ChatRequest, Message, ToolCall
from tests.llm_fakes import FakeProvider, openai_reply, sse
from tests.test_agent_flow import make_project, respond, text_stream, wait_idle

GEMINI = Endpoint(provider_id="g", provider_name="Gemini", kind="openai", base_url="https://gemini.test/v1", api_key="k")
SIGNATURE = {"google": {"thought_signature": "c2lnbmF0dXJl"}}


@pytest.fixture()
def provider():
    fake = FakeProvider()
    set_transport_override(fake.transport())
    yield fake
    set_transport_override(None)


def signed_stream(call_id: str = "call_1") -> bytes:
    return sse([
        (None, {"choices": [{"index": 0, "delta": {"tool_calls": [
            {"index": 0, "id": call_id, "type": "function", "function": {"name": "list_dir", "arguments": "{}"}, "extra_content": SIGNATURE},
        ]}}]}),
        (None, {"choices": [{"index": 0, "delta": {}, "finish_reason": "tool_calls"}]}),
        (None, "[DONE]"),
    ])  # fmt: skip


def test_stream_keeps_extra_content(provider):
    provider.on("POST", "/chat/completions", lambda _r, _b: httpx.Response(200, content=signed_stream()))

    async def go():
        return [e async for e in openai_compat.stream(GEMINI, "gemini-3", ChatRequest(messages=[Message.user("hi")]))]

    done = asyncio.run(go())[-1].result
    assert done.tool_calls[0].extra == SIGNATURE


def test_complete_keeps_extra_content_and_wire_sends_it_back(provider):
    provider.json("POST", "/chat/completions", openai_reply("", tool_calls=[
        {"id": "c1", "type": "function", "function": {"name": "list_dir", "arguments": "{}"}, "extra_content": SIGNATURE},
    ]))  # fmt: skip
    result = asyncio.run(openai_compat.complete(GEMINI, "gemini-3", ChatRequest(messages=[Message.user("hi")])))
    assert result.tool_calls[0].extra == SIGNATURE

    provider.json("POST", "/chat/completions", openai_reply("done"))
    plain = ToolCall(id="c2", name="list_dir", arguments={})
    messages = [
        Message.user("hi"),
        Message(role="assistant", content=None, tool_calls=[result.tool_calls[0], plain]),
        Message(role="tool", content="a.py", tool_call_id="c1", name="list_dir"),
        Message(role="tool", content="a.py", tool_call_id="c2", name="list_dir"),
    ]
    asyncio.run(openai_compat.complete(GEMINI, "gemini-3", ChatRequest(messages=messages)))
    calls = provider.requests[-1][1]["messages"][1]["tool_calls"]
    assert calls[0]["extra_content"] == SIGNATURE
    assert "extra_content" not in calls[1]  # nothing invented for calls that had none


def test_signature_survives_storage_between_agent_turns(agent_client, fake, shop_repo):
    fake.on("POST", "/chat/completions", respond(signed_stream("call_sig")), respond(text_stream("Listed the files.")))
    project = make_project(agent_client, shop_repo)
    session = agent_client.post(f"/api/projects/{project['id']}/sessions", json={"message": "What files are here?", "mode": "auto"}).json()
    assert wait_idle(agent_client, session["id"])["status"] == "idle"

    second = fake.requests[1][1]["messages"]
    assistant = next(m for m in second if m["role"] == "assistant" and m.get("tool_calls"))
    assert assistant["tool_calls"][0]["id"] == "call_sig"
    assert assistant["tool_calls"][0]["extra_content"] == SIGNATURE
