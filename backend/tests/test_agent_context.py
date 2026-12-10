"""Context management: cache-friendly requests, restorable outputs, masking, compaction, notes."""

import json

import httpx

from tests.llm_fakes import openai_reply
from tests.test_agent_flow import (
    BUGGY,
    events,
    make_project,
    respond,
    text_stream,
    tool_stream,
    wait_idle,
)


def _agent_requests(fake):
    """Requests made by the agent loop (not compaction summaries)."""
    return [body for _r, body in fake.requests if body.get("tools")]


def _last_tool_call_id(body: dict) -> str:
    for message in reversed(body["messages"]):
        for call in message.get("tool_calls") or []:
            return call["id"]
    raise AssertionError("no tool call in request")


def _scripted(*steps):
    """Agent turns in order; compaction requests (no tools) get a fixed summary instead."""
    queue = list(steps)

    def handle(request, body):
        if not body.get("tools"):  # compaction summary (not streamed)
            return httpx.Response(200, json=openai_reply("## Goal\nFix coupon totals.\n## Next steps\nRun the tests."))
        step = queue.pop(0) if len(queue) > 1 else queue[0]
        return step(request, body) if callable(step) else respond(step)(request, body)

    return handle


def test_requests_extend_the_previous_one_so_prompt_caching_works(agent_client, fake, shop_repo):
    fake.on(
        "POST",
        "/chat/completions",
        respond(tool_stream([("read_file", {"path": "shop/orders.py"})])),
        respond(tool_stream([("edit_file", {"path": "shop/orders.py", "old_text": BUGGY, "new_text": ""})])),
        respond(tool_stream([("run_tests", {})])),
        respond(text_stream("Fixed.")),
    )
    project = make_project(agent_client, shop_repo)
    created = agent_client.post(f"/api/projects/{project['id']}/sessions", json={"message": "fix coupons"}).json()
    assert wait_idle(agent_client, created["id"])["status"] == "idle"
    requests = _agent_requests(fake)
    assert len(requests) == 4
    for earlier, later in zip(requests, requests[1:], strict=False):
        assert later["messages"][: len(earlier["messages"])] == earlier["messages"], "prefix changed between calls"
        assert later["tools"] == earlier["tools"]


def test_long_output_is_saved_and_can_be_read_back(agent_client, fake, shop_repo):
    printer = "python -c \"[print(f'line {i}') for i in range(5000)]\""

    def read_back(request, body):
        return respond(tool_stream([("read_output", {"id": _last_tool_call_id(body), "offset": 4000, "limit": 3})]))(request, body)

    fake.on(
        "POST",
        "/chat/completions",
        respond(tool_stream([("run_command", {"command": printer})])),
        read_back,
        respond(text_stream("done")),
    )
    project = make_project(agent_client, shop_repo)
    created = agent_client.post(
        f"/api/projects/{project['id']}/sessions", json={"message": "print stuff", "mode": "auto"}
    ).json()
    assert wait_idle(agent_client, created["id"])["status"] == "idle"
    requests = _agent_requests(fake)
    shortened = requests[1]["messages"][-1]["content"]
    assert "output shortened" in shortened and "read_output" in shortened and len(shortened) < 14_000
    read = requests[2]["messages"][-1]["content"]
    assert "  4000| line 3998" in read and "  4002| line 4000" in read  # line 1 is the "$ command" header


def test_masking_then_compaction_keep_a_long_session_going(agent_client, fake, shop_repo):
    # A small window, so a handful of big command outputs crosses both thresholds.
    model = agent_client.post(
        f"/api/llm/providers/{agent_client.get('/api/llm/providers').json()[0]['id']}/models",
        json={"modelId": "gpt-small", "contextWindow": 15000},
    ).json()
    noisy = "python -c \"print('x' * 3000)\""
    # Failed commands are never masked (errors stay in context), so these push on to tier 2.
    failing = "python -c \"print('E' * 3000); raise SystemExit(1)\""
    # (Each command differs: the loop blocks a call repeated more than 3 times in a row.)
    steps = [tool_stream([("run_command", {"command": noisy.replace("3000", str(3000 + i))})]) for i in range(7)]
    steps.append(tool_stream([("todo_write", {"items": [{"content": "Fix coupons", "status": "in_progress"}]})]))
    steps.append(tool_stream([("notes", {"action": "write", "text": "orders.py applies the discount twice"})]))
    steps += [tool_stream([("run_command", {"command": failing.replace("3000", str(3000 + i))})]) for i in range(12)]
    steps.append(text_stream("All done."))
    fake.on("POST", "/chat/completions", _scripted(*steps))
    project = make_project(agent_client, shop_repo)
    created = agent_client.post(
        f"/api/projects/{project['id']}/sessions",
        json={"message": "Please keep the API stable while fixing this.", "mode": "auto", "modelRef": model["id"]},
    ).json()
    session = wait_idle(agent_client, created["id"], timeout=120)
    assert session["status"] == "idle", session

    log = events(agent_client, created["id"])
    tiers = [e["data"]["tier"] for e in log if e["type"] == "compaction"]
    assert 1 in tiers and 2 in tiers, tiers
    bodies = [json.dumps(b) for b in _agent_requests(fake)]
    assert any("cleared to save context" in b for b in bodies), "tier 1 never masked anything"

    last = _agent_requests(fake)[-1]["messages"]
    summary = next(m["content"] for m in last if m["role"] == "user" and "<session-summary>" in (m["content"] or ""))
    assert last[1]["content"] == summary, "the summary must come right after the system prompt"
    assert "Please keep the API stable" in summary, "the user's words must survive compaction verbatim"
    assert "Current state" in summary and "orders.py applies the discount twice" in summary
    # The summary went into the conversation, not the system prompt (which stays cacheable).
    assert "<session-summary>" not in last[0]["content"]


def test_context_length_error_compacts_and_retries(agent_client, fake, shop_repo):
    calls = {"n": 0}

    def too_long_once(request, body):
        calls["n"] += 1
        if calls["n"] == 3:
            return httpx.Response(400, json={"error": {"message": "This model's maximum context length is 8192 tokens"}})
        return None

    script = [
        tool_stream([("read_file", {"path": "shop/orders.py"})]),
        tool_stream([("read_file", {"path": "shop/__init__.py"})]),
        tool_stream([("read_file", {"path": "README.md"})]),
        text_stream("ok"),
    ]
    inner = _scripted(*script)

    def handle(request, body):
        if body.get("tools"):
            failure = too_long_once(request, body)
            if failure is not None:
                return failure
        return inner(request, body)

    fake.on("POST", "/chat/completions", handle)
    project = make_project(agent_client, shop_repo)
    created = agent_client.post(f"/api/projects/{project['id']}/sessions", json={"message": "look around"}).json()
    session = wait_idle(agent_client, created["id"])
    assert session["status"] == "idle", session
    compactions = [e["data"] for e in events(agent_client, created["id"]) if e["type"] == "compaction"]
    assert compactions and compactions[0]["tier"] == 2 and "too long" in compactions[0]["reason"]
