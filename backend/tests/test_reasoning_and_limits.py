"""Reasoning carry-over and reasoning effort (per model), and the per-project step and task budget limits."""

import json
import time

import pytest

from app.llm.adapters.base import Endpoint
from app.llm.adapters.openai_compat import MAX_CARRIED_REASONING_CHARS, build_payload, carried_reasoning
from app.llm.gateway import Target, _effective_request, reasoning_carried
from app.llm.types import ChatRequest, Message, ToolCall
from tests.llm_fakes import sse
from tests.test_agent_flow import make_project, respond, wait_idle


def _history(reasoning: str = "I should read the file first.") -> list[Message]:
    call = ToolCall(id="c1", name="read_file", arguments={"path": "a.py"})
    return [
        Message.user("fix it"),
        Message(role="assistant", content=None, tool_calls=[call], reasoning=reasoning),
        Message(role="tool", content="print(1)", tool_call_id="c1", name="read_file"),
    ]


def _endpoint(base_url: str = "https://api.deepseek.com/v1", kind: str = "openai") -> Endpoint:
    return Endpoint(provider_id="p", provider_name="P", kind=kind, base_url=base_url)


# ---------------------------------------------------------------- adapter payload


def test_reasoning_is_sent_back_only_when_carried():
    carried = build_payload(_endpoint(), "m", ChatRequest(messages=_history(), carry_reasoning=True), stream=False)
    assistant = carried["messages"][1]
    assert assistant["reasoning_content"] == "I should read the file first."
    assert assistant["tool_calls"][0]["function"]["name"] == "read_file"

    plain = build_payload(_endpoint(), "m", ChatRequest(messages=_history()), stream=False)
    assert "reasoning_content" not in plain["messages"][1]
    # user and tool messages never carry it
    assert all("reasoning_content" not in m for m in carried["messages"] if m["role"] != "assistant")


def test_reasoning_effort_is_sent_when_set_and_valid():
    payload = build_payload(_endpoint(), "m", ChatRequest(messages=_history(), reasoning_effort="high"), stream=True)
    assert payload["reasoning_effort"] == "high"
    assert "reasoning_effort" not in build_payload(_endpoint(), "m", ChatRequest(messages=_history()), stream=False)
    assert "reasoning_effort" not in build_payload(
        _endpoint(), "m", ChatRequest(messages=_history(), reasoning_effort="turbo"), stream=False
    )


def test_long_reasoning_is_capped_deterministically_keeping_the_end():
    text = "start " + "x" * (MAX_CARRIED_REASONING_CHARS * 2) + " conclusion"
    capped = carried_reasoning(text)
    assert capped.endswith(" conclusion") and capped.startswith("…")
    assert len(capped) == MAX_CARRIED_REASONING_CHARS + 1
    assert carried_reasoning(text) == capped  # same input, same bytes: the prompt cache keeps working
    assert carried_reasoning("short") == "short"


# ---------------------------------------------------------------- gateway rules


@pytest.mark.parametrize(
    ("setting", "kind", "base_url", "expected"),
    [
        (None, "openai", "https://api.deepseek.com/v1", True),
        (None, "openai", "http://vllm:8000/v1", True),
        (None, "openai", "https://api.openai.com/v1", False),
        (None, "azure", "https://x.openai.azure.com", False),
        (None, "anthropic", "https://api.anthropic.com", False),
        (True, "openai", "https://api.openai.com/v1", True),
        (False, "openai", "https://api.deepseek.com/v1", False),
        (True, "anthropic", "https://api.anthropic.com", False),  # needs signed thinking blocks
    ],
)
def test_reasoning_carry_rules(setting, kind, base_url, expected):
    assert reasoning_carried(setting, kind, base_url) is expected


def test_effective_request_applies_model_settings_without_overriding_the_caller():
    target = Target(model_ref="r", model_id="m", endpoint=_endpoint(), reasoning_effort="low")
    request = _effective_request(target, ChatRequest(messages=_history()))
    assert request.reasoning_effort == "low" and request.carry_reasoning is True
    explicit = _effective_request(target, ChatRequest(messages=_history(), reasoning_effort="high"))
    assert explicit.reasoning_effort == "high"
    openai = Target(model_ref="r", model_id="m", endpoint=_endpoint("https://api.openai.com/v1"))
    untouched = ChatRequest(messages=_history())
    assert _effective_request(openai, untouched) is untouched


# ---------------------------------------------------------------- end to end


def _reasoning_tool_stream(reasoning: str, name: str, args: dict) -> bytes:
    return sse([
        (None, {"choices": [{"index": 0, "delta": {"reasoning_content": reasoning}}]}),
        (None, {"choices": [{"index": 0, "delta": {"tool_calls": [
            {"index": 0, "id": f"call_{time.monotonic_ns()}", "function": {"name": name, "arguments": json.dumps(args)}}
        ]}}]}),
        (None, {"choices": [{"index": 0, "delta": {}, "finish_reason": "tool_calls"}]}),
        (None, {"choices": [], "usage": {"prompt_tokens": 100, "completion_tokens": 20}}),
        (None, "[DONE]"),
    ])  # fmt: skip


def _text_stream(text: str) -> bytes:
    return sse([
        (None, {"choices": [{"index": 0, "delta": {"content": text}}]}),
        (None, {"choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}]}),
        (None, {"choices": [], "usage": {"prompt_tokens": 100, "completion_tokens": 5}}),
        (None, "[DONE]"),
    ])  # fmt: skip


def test_session_sends_reasoning_back_and_uses_the_models_effort(agent_client, fake, shop_repo):
    patched = agent_client.patch(
        f"/api/llm/models/{agent_client.model_id}", json={"carryReasoning": True, "reasoningEffort": "high"}
    )
    assert patched.status_code == 200, patched.text
    assert patched.json()["carryReasoning"] is True and patched.json()["reasoningEffort"] == "high"
    fake.on(
        "POST",
        "/chat/completions",
        respond(
            _reasoning_tool_stream("The coupon logic lives in orders.py.", "read_file", {"path": "shop/orders.py"})
        ),
        respond(_text_stream("Found it.")),
    )
    project = make_project(agent_client, shop_repo)
    created = agent_client.post(
        f"/api/projects/{project['id']}/sessions", json={"message": "Where is the coupon logic?"}
    )
    session = wait_idle(agent_client, created.json()["id"])
    assert session["status"] == "idle", session

    agent_calls = [
        body for request, body in fake.requests if request.url.path.endswith("/chat/completions") and body.get("stream")
    ]
    assert len(agent_calls) >= 2
    assert all(body["reasoning_effort"] == "high" for body in agent_calls)
    second = agent_calls[1]["messages"]
    assistant = next(m for m in second if m["role"] == "assistant")
    assert assistant["reasoning_content"] == "The coupon logic lives in orders.py."

    # Clearing the settings returns to the defaults (OpenAI preset: no carry, no effort sent).
    cleared = agent_client.patch(
        f"/api/llm/models/{agent_client.model_id}", json={"carryReasoning": None, "reasoningEffort": ""}
    ).json()
    assert cleared["carryReasoning"] is None and cleared["reasoningEffort"] is None


# ---------------------------------------------------------------- limits


def test_step_limit_defaults_and_project_setting():
    from app.agent.loop import MAX_MODEL_CALLS_PER_RUN, MAX_MODEL_CALLS_PER_TASK, step_limit

    assert step_limit("chat", {}) == MAX_MODEL_CALLS_PER_RUN == 60
    assert step_limit("task", None) == MAX_MODEL_CALLS_PER_TASK == 200
    assert step_limit("task", {"max_steps": 40}) == 40


def test_project_limit_settings_are_validated():
    from app.agent.projects import ProjectError, clean_settings

    assert clean_settings({"max_steps": "120", "task_budget_usd": "2.5"}) == {"max_steps": 120, "task_budget_usd": 2.5}
    assert clean_settings({"max_steps": "", "task_budget_usd": None}) == {}
    for bad in ({"max_steps": 5}, {"max_steps": 5000}, {"max_steps": "lots"}, {"task_budget_usd": -1}):
        with pytest.raises(ProjectError):
            clean_settings(bad)


def test_task_budget_defaults():
    from app.agent.tasks import DEFAULT_TASK_BUDGET_USD, task_budget

    assert task_budget(None, {}) == DEFAULT_TASK_BUDGET_USD
    assert task_budget(1.0, {"task_budget_usd": 9}) == 1.0  # the item's own budget wins
    assert task_budget(None, {"task_budget_usd": 9}) == 9.0
    assert task_budget(None, {"task_budget_usd": 0}) is None  # 0 = no limit


def test_chat_run_pauses_at_the_projects_step_limit(agent_client, fake, shop_repo):
    project = make_project(agent_client, shop_repo)
    saved = agent_client.patch(f"/api/projects/{project['id']}", json={"settings": {"max_steps": 10}})
    assert saved.status_code == 200, saved.text
    endless = [respond(_reasoning_tool_stream("", "list_dir", {"path": f"shop/{n}"})) for n in range(12)]
    fake.on("POST", "/chat/completions", *endless, respond(_text_stream("done")))
    created = agent_client.post(f"/api/projects/{project['id']}/sessions", json={"message": "look around"})
    session = wait_idle(agent_client, created.json()["id"])
    assert session["status"] == "idle"
    calls = [b for r, b in fake.requests if r.url.path.endswith("/chat/completions") and b.get("stream")]
    assert len(calls) == 10
    log = agent_client.get(f"/api/sessions/{session['id']}/events", params={"follow": "false"}).json()
    assert any("Paused after 10 steps" in json.dumps(e["data"]) for e in log)
