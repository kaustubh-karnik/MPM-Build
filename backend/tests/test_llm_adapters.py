import asyncio

import httpx
import pytest

from app.llm.adapters import anthropic, openai_compat
from app.llm.adapters.base import Endpoint, set_transport_override
from app.llm.errors import LlmError, classify_http_error
from app.llm.types import ChatRequest, Message, ToolCall, ToolSpec, split_reasoning
from tests.llm_fakes import FakeProvider, openai_reply, openai_stream, sse

TOOL = ToolSpec("read_file", "Read a file", {"type": "object", "properties": {"path": {"type": "string"}}})


@pytest.fixture()
def fake():
    provider = FakeProvider()
    set_transport_override(provider.transport())
    yield provider
    set_transport_override(None)


def run(coro):
    return asyncio.run(coro)


async def collect(agen):
    return [event async for event in agen]


OPENAI = Endpoint(provider_id="p1", provider_name="Fake", kind="openai", base_url="https://fake.test/v1", api_key="sk-secret-key")
ANTHROPIC = Endpoint(provider_id="p2", provider_name="Claude", kind="anthropic", base_url="https://api.anthropic.test", api_key="sk-ant-xyz")


# ---------------------------------------------------------------- OpenAI-compatible


def test_openai_complete_parses_tool_calls_usage_and_reasoning(fake):
    fake.json(
        "POST",
        "/chat/completions",
        openai_reply(
            "<think>check the file first</think>Reading it.",
            tool_calls=[{"id": "c1", "type": "function", "function": {"name": "read_file", "arguments": '{"path": "a.py"}'}}],
        ),
    )
    result = run(openai_compat.complete(OPENAI, "gpt-x", ChatRequest(messages=[Message.user("hi")], tools=[TOOL])))

    assert result.content == "Reading it."
    assert result.reasoning == "check the file first"
    assert result.tool_calls[0].name == "read_file"
    assert result.tool_calls[0].arguments == {"path": "a.py"}
    assert result.usage.input_tokens == 12 and result.usage.output_tokens == 3

    request, body = fake.requests[0]
    assert request.headers["authorization"] == "Bearer sk-secret-key"
    assert body["model"] == "gpt-x"
    assert body["tools"][0]["function"]["name"] == "read_file"
    assert body["tool_choice"] == "auto"


def test_openai_bad_tool_arguments_are_reported_not_raised(fake):
    fake.json(
        "POST",
        "/chat/completions",
        openai_reply("", tool_calls=[{"id": "c1", "function": {"name": "read_file", "arguments": "{not json"}}]),
    )
    result = run(openai_compat.complete(OPENAI, "m", ChatRequest(messages=[Message.user("hi")], tools=[TOOL])))
    assert result.tool_calls[0].arguments == {}
    assert result.tool_calls[0].arguments_error


def test_openai_stream_assembles_text_tool_calls_and_usage(fake):
    events = [
        (None, {"choices": [{"index": 0, "delta": {"content": "Let me "}}]}),
        (None, {"choices": [{"index": 0, "delta": {"content": "look."}}]}),
        (None, {"choices": [{"index": 0, "delta": {"tool_calls": [{"index": 0, "id": "c9", "function": {"name": "read_file", "arguments": '{"pa'}}]}}]}),
        (None, {"choices": [{"index": 0, "delta": {"tool_calls": [{"index": 0, "function": {"arguments": 'th": "b.py"}'}}]}}]}),
        (None, {"choices": [{"index": 0, "delta": {}, "finish_reason": "tool_calls"}]}),
        (None, {"choices": [], "usage": {"prompt_tokens": 40, "completion_tokens": 9}}),
        (None, "[DONE]"),
    ]
    fake.on("POST", "/chat/completions", lambda _r, _b: httpx.Response(200, content=sse(events)))

    out = run(collect(openai_compat.stream(OPENAI, "m", ChatRequest(messages=[Message.user("hi")], tools=[TOOL]))))
    texts = [e.text for e in out if e.kind == "text"]
    calls = [e.tool_call for e in out if e.kind == "tool_call"]
    done = out[-1].result

    assert texts == ["Let me ", "look."]
    assert calls[0].id == "c9" and calls[0].arguments == {"path": "b.py"}
    assert done.content == "Let me look."
    assert done.finish_reason == "tool_calls"
    assert done.usage.input_tokens == 40
    assert fake.requests[0][1]["stream_options"] == {"include_usage": True}


def test_gemini_is_asked_for_usage_and_its_thinking_counts_as_output(fake):
    """As Gemini sends it: usage on every chunk, so far; thinking only in the total."""
    from app.llm.presets import get_preset

    assert get_preset("gemini").stream_usage
    events = [
        (None, {"choices": [{"index": 0, "delta": {"content": "Yes"}}], "usage": {"prompt_tokens": 17, "completion_tokens": 0, "total_tokens": 700}}),
        (None, {"choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}], "usage": {"prompt_tokens": 17, "completion_tokens": 1, "total_tokens": 825}}),
        (None, "[DONE]"),
    ]
    fake.on("POST", "/chat/completions", lambda _r, _b: httpx.Response(200, content=sse(events)))
    done = run(collect(openai_compat.stream(OPENAI, "m", ChatRequest(messages=[Message.user("hi")]))))[-1].result
    assert (done.usage.input_tokens, done.usage.output_tokens) == (17, 808)


@pytest.mark.parametrize(("data", "expected"), [
    ({"prompt_tokens": 40, "completion_tokens": 9, "total_tokens": 49}, (40, 9)),
    ({"prompt_tokens": 40, "completion_tokens": 9}, (40, 9)),  # no total
    ({"prompt_tokens": 40, "completion_tokens": 9, "total_tokens": 20}, (40, 9)),  # a total that makes no sense
])  # fmt: skip
def test_usage_of_other_providers_is_unchanged(data, expected):
    usage = openai_compat._usage(data)
    assert (usage.input_tokens, usage.output_tokens) == expected


def test_empty_usage_does_not_replace_a_real_one():
    assert openai_compat._usage({}) is None and openai_compat._usage(None) is None


def test_openai_sends_tool_results_in_wire_format(fake):
    fake.json("POST", "/chat/completions", openai_reply("done"))
    call = ToolCall(id="c1", name="read_file", arguments={"path": "a.py"}, raw_arguments='{"path": "a.py"}')
    messages = [
        Message.user("fix it"),
        Message(role="assistant", content=None, tool_calls=[call]),
        Message(role="tool", content="print(1)", tool_call_id="c1", name="read_file"),
    ]
    run(openai_compat.complete(OPENAI, "m", ChatRequest(messages=messages)))
    wire = fake.requests[0][1]["messages"]
    assert wire[1]["tool_calls"][0]["function"]["arguments"] == '{"path": "a.py"}'
    assert wire[2] == {"role": "tool", "tool_call_id": "c1", "content": "print(1)"}


def test_azure_uses_deployment_url_and_api_key_header(fake):
    fake.json("POST", "/chat/completions", openai_reply("ok"))
    azure = Endpoint(
        provider_id="a", provider_name="Azure", kind="azure", base_url="https://res.openai.azure.com", api_key="az-key-123"
    )
    run(openai_compat.complete(azure, "my-deploy", ChatRequest(messages=[Message.user("hi")])))
    request, body = fake.requests[0]
    assert request.url.path == "/openai/deployments/my-deploy/chat/completions"
    assert request.url.params["api-version"]
    assert request.headers["api-key"] == "az-key-123"
    assert "authorization" not in request.headers
    assert "model" not in body


def test_openai_list_models_reads_context_fields_and_strips_prefix(fake):
    fake.json(
        "GET",
        "/models",
        {"data": [{"id": "models/gemini-x", "context_length": 1048576}, {"id": "llama", "max_model_len": 32768}, {"x": 1}]},
    )
    endpoint = Endpoint(provider_id="g", provider_name="G", kind="openai", base_url="https://fake.test/v1", strip_model_prefix="models/")
    models = run(openai_compat.list_models(endpoint))
    assert [(m.model_id, m.context_window) for m in models] == [("gemini-x", 1048576), ("llama", 32768)]


@pytest.mark.parametrize(
    ("status", "body", "kind", "transient"),
    [
        (401, '{"error": {"message": "bad key"}}', "auth", False),
        (404, "{}", "not_found", False),
        (429, '{"error": "slow down"}', "rate_limit", True),
        (503, "overloaded", "provider_unavailable", True),
        (400, '{"error": {"message": "This model\'s maximum context length is 8192 tokens"}}', "context_length", False),
        (400, '{"error": {"message": "tools not supported"}}', "bad_request", False),
    ],
)
def test_http_errors_are_classified(fake, status, body, kind, transient):
    fake.on("POST", "/chat/completions", lambda _r, _b: httpx.Response(status, text=body))
    with pytest.raises(LlmError) as info:
        run(openai_compat.complete(OPENAI, "m", ChatRequest(messages=[Message.user("hi")])))
    assert info.value.kind == kind
    assert info.value.transient is transient
    assert classify_http_error(status, body) == kind


def test_error_messages_never_contain_the_api_key(fake):
    fake.json("POST", "/chat/completions", {"error": {"message": "Incorrect API key provided: sk-secret-key"}}, status=401)
    with pytest.raises(LlmError) as info:
        run(openai_compat.complete(OPENAI, "m", ChatRequest(messages=[Message.user("hi")])))
    assert "sk-secret-key" not in str(info.value)


def test_connection_failure_is_transient():
    def boom(request):
        raise httpx.ConnectError("refused", request=request)

    set_transport_override(httpx.MockTransport(boom))
    try:
        with pytest.raises(LlmError) as info:
            run(openai_compat.complete(OPENAI, "m", ChatRequest(messages=[Message.user("hi")])))
        assert info.value.kind == "connection" and info.value.transient
    finally:
        set_transport_override(None)


# ---------------------------------------------------------------- Anthropic


def test_anthropic_payload_merges_tool_results_and_extracts_system(fake):
    fake.json(
        "POST",
        "/v1/messages",
        {"content": [{"type": "text", "text": "ok"}], "stop_reason": "end_turn", "usage": {"input_tokens": 5, "output_tokens": 1}},
    )
    calls = [
        ToolCall(id="t1", name="read_file", arguments={"path": "a"}),
        ToolCall(id="t2", name="read_file", arguments={"path": "b"}),
    ]
    messages = [
        Message.system("be brief"),
        Message.user("hi"),
        Message(role="assistant", content="reading", tool_calls=calls),
        Message(role="tool", content="A", tool_call_id="t1"),
        Message(role="tool", content="B", tool_call_id="t2"),
    ]
    result = run(anthropic.complete(ANTHROPIC, "claude-x", ChatRequest(messages=messages, tools=[TOOL])))
    assert result.content == "ok"

    request, body = fake.requests[0]
    assert request.headers["x-api-key"] == "sk-ant-xyz"
    assert request.headers["anthropic-version"]
    # Prompt-cache breakpoints: end of system, end of tools, newest message.
    assert body["system"] == [{"type": "text", "text": "be brief", "cache_control": {"type": "ephemeral"}}]
    assert body["tools"][-1]["cache_control"] == {"type": "ephemeral"}
    assert body["messages"][-1]["content"][-1]["cache_control"] == {"type": "ephemeral"}
    assert "cache_control" not in body["messages"][-1]["content"][0]
    assert body["max_tokens"] > 0
    assert [m["role"] for m in body["messages"]] == ["user", "assistant", "user"]
    assert [b["tool_use_id"] for b in body["messages"][2]["content"]] == ["t1", "t2"]
    assert body["tools"][0]["input_schema"]["type"] == "object"


def test_anthropic_stream_text_and_tool_use(fake):
    events = [
        ("message_start", {"type": "message_start", "message": {"usage": {"input_tokens": 30, "output_tokens": 1}}}),
        ("content_block_start", {"type": "content_block_start", "index": 0, "content_block": {"type": "text", "text": ""}}),
        ("content_block_delta", {"type": "content_block_delta", "index": 0, "delta": {"type": "text_delta", "text": "Hi "}}),
        ("content_block_delta", {"type": "content_block_delta", "index": 0, "delta": {"type": "text_delta", "text": "there"}}),
        ("content_block_stop", {"type": "content_block_stop", "index": 0}),
        ("content_block_start", {"type": "content_block_start", "index": 1, "content_block": {"type": "tool_use", "id": "tu1", "name": "read_file", "input": {}}}),
        ("content_block_delta", {"type": "content_block_delta", "index": 1, "delta": {"type": "input_json_delta", "partial_json": '{"path":'}}),
        ("content_block_delta", {"type": "content_block_delta", "index": 1, "delta": {"type": "input_json_delta", "partial_json": ' "c.py"}'}}),
        ("content_block_stop", {"type": "content_block_stop", "index": 1}),
        ("message_delta", {"type": "message_delta", "delta": {"stop_reason": "tool_use"}, "usage": {"output_tokens": 22}}),
        ("message_stop", {"type": "message_stop"}),
    ]
    fake.on("POST", "/v1/messages", lambda _r, _b: httpx.Response(200, content=sse(events)))
    out = run(collect(anthropic.stream(ANTHROPIC, "claude-x", ChatRequest(messages=[Message.user("hi")], tools=[TOOL]))))
    done = out[-1].result
    assert done.content == "Hi there"
    assert done.tool_calls[0].arguments == {"path": "c.py"}
    assert done.finish_reason == "tool_use"
    assert (done.usage.input_tokens, done.usage.output_tokens) == (30, 22)


def test_anthropic_overloaded_stream_error_is_transient(fake):
    events = [("error", {"type": "error", "error": {"type": "overloaded_error", "message": "Overloaded"}})]
    fake.on("POST", "/v1/messages", lambda _r, _b: httpx.Response(200, content=sse(events)))
    with pytest.raises(LlmError) as info:
        run(collect(anthropic.stream(ANTHROPIC, "claude-x", ChatRequest(messages=[Message.user("hi")]))))
    assert info.value.transient


def test_split_reasoning():
    assert split_reasoning("<think>a</think>\nanswer") == ("answer", "a")
    assert split_reasoning("plain") == ("plain", None)


def test_stream_helper_matches_openai_stream_fixture(fake):
    fake.on("POST", "/chat/completions", lambda _r, _b: httpx.Response(200, content=openai_stream(["a", "b"])))
    out = run(collect(openai_compat.stream(OPENAI, "m", ChatRequest(messages=[Message.user("x")]))))
    assert out[-1].result.content == "ab"


def test_anthropic_usage_counts_cached_prompt_tokens_and_cost_prices_them():
    from app.llm import gateway
    from app.llm.adapters import anthropic
    from app.llm.types import ChatResult

    usage = anthropic._usage({"input_tokens": 100, "cache_read_input_tokens": 900, "cache_creation_input_tokens": 50})
    usage = anthropic._usage({"output_tokens": 10}, usage)
    assert (usage.input_tokens, usage.cache_read_tokens, usage.cache_write_tokens, usage.output_tokens) == (1050, 900, 50, 10)

    target = gateway.Target("m", "claude-x", None, input_price_per_mtok=1_000_000, output_price_per_mtok=0)  # $1/token
    cost = gateway._cost(target, ChatResult(content="", tool_calls=[], finish_reason="stop", model="claude-x", usage=usage))
    assert cost == 100 + 900 * gateway.CACHE_READ_PRICE_FACTOR + 50 * gateway.CACHE_WRITE_PRICE_FACTOR
