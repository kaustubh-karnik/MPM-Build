"""End-to-end agent runs through the API with a scripted fake model and real git/tests."""

import json
import subprocess
import time

import httpx

from tests.llm_fakes import sse

BUGGY = "        total = apply_discount(total, coupon_percent)  # BUG: discount applied twice\n"


def tool_stream(calls: list[tuple[str, dict]], text: str = "") -> bytes:
    events: list = []
    if text:
        events.append((None, {"choices": [{"index": 0, "delta": {"content": text}}]}))
    for index, (name, args) in enumerate(calls):
        events.append(
            (None, {"choices": [{"index": 0, "delta": {"tool_calls": [
                {"index": index, "id": f"call_{name}_{time.monotonic_ns()}", "function": {"name": name, "arguments": json.dumps(args)}}
            ]}}]})
        )  # fmt: skip
    events.append((None, {"choices": [{"index": 0, "delta": {}, "finish_reason": "tool_calls" if calls else "stop"}]}))
    events.append((None, {"choices": [], "usage": {"prompt_tokens": 100, "completion_tokens": 20}}))
    events.append((None, "[DONE]"))
    return sse(events)


def text_stream(text: str) -> bytes:
    return tool_stream([], text)


def respond(body: bytes):
    return lambda _r, _b: httpx.Response(200, content=body, headers={"content-type": "text/event-stream"})


def make_project(client, repo):
    response = client.post("/api/projects", json={"source": "local", "path": str(repo)})
    assert response.status_code == 201, response.text
    return response.json()


def wait_idle(client, session_id, timeout=60):
    deadline = time.time() + timeout
    while time.time() < deadline:
        session = client.get(f"/api/sessions/{session_id}").json()
        if session["status"] not in ("queued", "running"):
            return session
        time.sleep(0.1)
    raise AssertionError(f"session still {session['status']}")


def events(client, session_id):
    return client.get(f"/api/sessions/{session_id}/events", params={"follow": "false"}).json()


def test_agent_fixes_bug_runs_tests_and_checkpoints(agent_client, fake, shop_repo):
    fake.on(
        "POST",
        "/chat/completions",
        respond(tool_stream([("find_relevant_files", {"query": "coupon discount order total"}), ("read_file", {"path": "shop/orders.py"})], "Let me look.")),
        respond(tool_stream([("edit_file", {"path": "shop/orders.py", "old_text": BUGGY, "new_text": ""})])),
        respond(tool_stream([("run_tests", {})])),
        respond(text_stream("Fixed: the coupon was applied twice in shop/orders.py. All tests pass.")),
    )
    project = make_project(agent_client, shop_repo)
    assert project["detectedTestCommand"] == "python -m pytest -q"
    created = agent_client.post(
        f"/api/projects/{project['id']}/sessions", json={"message": "Coupon totals are wrong, fix it"}
    )
    assert created.status_code == 201, created.text
    session = wait_idle(agent_client, created.json()["id"])
    assert session["status"] == "idle", session
    assert session["title"] == "Coupon totals are wrong, fix it"
    assert session["inputTokens"] == 400 and session["outputTokens"] == 80

    # The user's checkout is untouched; the session branch has the fix.
    assert BUGGY in (shop_repo / "shop" / "orders.py").read_text(encoding="utf-8")
    assert subprocess.run(["git", "status", "--porcelain"], cwd=shop_repo, capture_output=True, text=True).stdout == ""
    diff = agent_client.get(f"/api/sessions/{session['id']}/diff").json()
    assert [f["path"] for f in diff["files"]] == ["shop/orders.py"]
    assert diff["deletions"] == 1

    log = events(agent_client, session["id"])
    types = [e["type"] for e in log]
    assert types[0] == "session.created"
    assert "assistant.delta" in types and "checkpoint" in types
    tests = [e["data"] for e in log if e["type"] == "test.result"]
    assert tests and tests[-1]["outcome"] == "passed" and tests[-1]["passed"] == 6
    results = {e["data"]["name"]: e["data"] for e in log if e["type"] == "tool.result"}
    assert "shop/orders.py" in results["find_relevant_files"]["content"]
    assert results["edit_file"]["ok"] and "-        total = apply_discount" in results["edit_file"]["data"]["diff"]
    assert log[-1]["type"] == "status" and log[-1]["data"]["status"] == "idle"

    # The model saw the tool results, in order, on later calls.
    last_request = fake.requests[-1][1]
    roles = [m["role"] for m in last_request["messages"]]
    assert roles[0] == "system" and roles.count("tool") == 4
    assert "python -m pytest -q" in last_request["messages"][0]["content"]

    # Rewind the code to the session start: the fix disappears, conversation kept.
    checkpoints = agent_client.get(f"/api/sessions/{session['id']}/checkpoints").json()
    assert [c["number"] for c in checkpoints] == [0, 1]
    rewound = agent_client.post(
        f"/api/sessions/{session['id']}/rewind", json={"checkpointId": checkpoints[0]["id"], "code": True, "conversation": False}
    )
    assert rewound.status_code == 200, rewound.text
    assert agent_client.get(f"/api/sessions/{session['id']}/diff").json()["files"] == []


def test_review_mode_asks_before_commands_and_resumes(agent_client, fake, shop_repo):
    fake.on(
        "POST",
        "/chat/completions",
        respond(tool_stream([("run_command", {"command": "pip list"})])),
        respond(text_stream("Done listing.")),
    )
    project = make_project(agent_client, shop_repo)
    session = agent_client.post(f"/api/projects/{project['id']}/sessions", json={"message": "what is installed?"}).json()
    session = wait_idle(agent_client, session["id"])
    assert session["status"] == "awaiting_approval"
    request = next(e["data"] for e in events(agent_client, session["id"]) if e["type"] == "approval.request")
    assert request["name"] == "run_command" and request["arguments"] == {"command": "pip list"}

    decided = agent_client.post(
        f"/api/sessions/{session['id']}/approvals/{request['approvalId']}", json={"decision": "approve", "always": True}
    )
    assert decided.status_code == 200, decided.text
    session = wait_idle(agent_client, session["id"])
    assert session["status"] == "idle"
    result = next(e["data"] for e in events(agent_client, session["id"]) if e["type"] == "tool.result")
    assert result["name"] == "run_command" and "exit code 0" in result["summary"]
    rules = agent_client.get(f"/api/projects/{project['id']}").json()["settings"]["permission_rules"]
    assert rules == [{"tool": "run_command", "pattern": "pip list", "action": "allow", "match": "exact"}]


def test_denied_call_and_new_message_keep_history_valid(agent_client, fake, shop_repo):
    fake.on(
        "POST",
        "/chat/completions",
        respond(tool_stream([("run_command", {"command": "make deploy"}), ("read_file", {"path": "README.md"})])),
        respond(text_stream("OK, I won't.")),
    )
    project = make_project(agent_client, shop_repo)
    session = agent_client.post(f"/api/projects/{project['id']}/sessions", json={"message": "deploy"}).json()
    assert wait_idle(agent_client, session["id"])["status"] == "awaiting_approval"
    # Instead of answering, the user types a new message: pending calls are closed, not run.
    agent_client.post(f"/api/sessions/{session['id']}/messages", json={"content": "never mind, don't deploy"})
    assert wait_idle(agent_client, session["id"])["status"] == "idle"
    messages = fake.requests[-1][1]["messages"]
    tool_messages = [m for m in messages if m["role"] == "tool"]
    assert len(tool_messages) == 2 and all("Not run" in m["content"] for m in tool_messages)
    assert messages[-1]["role"] == "user" and "never mind" in messages[-1]["content"]


def test_ask_user_pauses_and_answer_resumes(agent_client, fake, shop_repo):
    fake.on(
        "POST",
        "/chat/completions",
        respond(tool_stream([("ask_user", {"question": "Round to cents?", "options": ["yes", "no"]})])),
        respond(text_stream("Will round.")),
    )
    project = make_project(agent_client, shop_repo)
    session = agent_client.post(f"/api/projects/{project['id']}/sessions", json={"message": "add rounding"}).json()
    assert wait_idle(agent_client, session["id"])["status"] == "awaiting_input"
    question = next(e["data"] for e in events(agent_client, session["id"]) if e["type"] == "question")
    assert question["options"] == ["yes", "no"]
    agent_client.post(f"/api/sessions/{session['id']}/messages", json={"content": "yes"})
    assert wait_idle(agent_client, session["id"])["status"] == "idle"
    tool_message = next(m for m in fake.requests[-1][1]["messages"] if m["role"] == "tool")
    assert tool_message["content"] == "The user answered: yes"


def test_plan_mode_refuses_edits(agent_client, fake, shop_repo):
    fake.on(
        "POST",
        "/chat/completions",
        respond(tool_stream([("edit_file", {"path": "shop/orders.py", "old_text": BUGGY, "new_text": ""})])),
        respond(text_stream("Here is my plan.")),
    )
    project = make_project(agent_client, shop_repo)
    session = agent_client.post(
        f"/api/projects/{project['id']}/sessions", json={"message": "plan the fix", "mode": "plan"}
    ).json()
    assert wait_idle(agent_client, session["id"])["status"] == "idle"
    first_request = fake.requests[0][1]
    # The tool list is the same in every mode (a mode switch must not change the cached prefix);
    # the permission layer is what refuses the edit.
    assert "edit_file" in {t["function"]["name"] for t in first_request["tools"]}
    result = next(e["data"] for e in events(agent_client, session["id"]) if e["type"] == "tool.result")
    assert not result["ok"] and "Plan mode" in result["content"]
    assert agent_client.get(f"/api/sessions/{session['id']}/diff").json()["files"] == []


def test_text_protocol_for_models_without_tools(agent_client, fake, shop_repo):
    agent_client.patch(f"/api/llm/models/{agent_client.model_id}", json={"supportsTools": False})
    fake.on(
        "POST",
        "/chat/completions",
        respond(text_stream('Reading.\n<tool_call>{"name": "read_file", "arguments": {"path": "README.md"}}</tool_call>')),
        respond(text_stream("The README describes a tiny shop.")),
    )
    project = make_project(agent_client, shop_repo)
    session = agent_client.post(f"/api/projects/{project['id']}/sessions", json={"message": "what is this?"}).json()
    assert wait_idle(agent_client, session["id"])["status"] == "idle"
    first, second = fake.requests[0][1], fake.requests[1][1]
    assert "tools" not in first and "<tool_call>" in first["messages"][0]["content"]
    assert second["messages"][-1]["role"] == "user" and "<tool_result" in second["messages"][-1]["content"]
    messages = [e["data"] for e in events(agent_client, session["id"]) if e["type"] == "assistant.message"]
    assert messages[0]["content"] == "Reading." and messages[0]["toolCalls"][0]["name"] == "read_file"


def test_llm_failure_ends_in_error_state(agent_client, fake, shop_repo):
    fake.on("POST", "/chat/completions", lambda _r, _b: httpx.Response(401, json={"error": {"message": "bad key"}}))
    project = make_project(agent_client, shop_repo)
    session = agent_client.post(f"/api/projects/{project['id']}/sessions", json={"message": "hi"}).json()
    session = wait_idle(agent_client, session["id"])
    assert session["status"] == "error" and "auth" in session["statusDetail"].lower()


def test_cancel_stops_a_long_command(agent_client, fake, shop_repo):
    fake.on(
        "POST",
        "/chat/completions",
        respond(tool_stream([("run_command", {"command": "sleep 30"})])),
        respond(text_stream("never reached")),
    )
    project = make_project(agent_client, shop_repo)
    agent_client.patch(f"/api/projects/{project['id']}", json={"defaultMode": "auto"})
    session = agent_client.post(f"/api/projects/{project['id']}/sessions", json={"message": "wait"}).json()
    deadline = time.time() + 20
    while time.time() < deadline:
        if any(e["type"] == "tool.start" for e in events(agent_client, session["id"])):
            break
        time.sleep(0.1)
    started = time.time()
    agent_client.post(f"/api/sessions/{session['id']}/cancel")
    session = wait_idle(agent_client, session["id"], timeout=30)
    assert session["status"] == "cancelled"
    assert time.time() - started < 15
    assert len(fake.requests) == 1  # the model was not called again


def test_project_validation(agent_client, tmp_path):
    plain = tmp_path / "plain"
    plain.mkdir()
    (plain / "a.txt").write_text("x", encoding="utf-8")
    response = agent_client.post("/api/projects", json={"source": "local", "path": str(plain)})
    assert response.status_code == 400 and "not a git repository" in response.json()["detail"]["message"]
    response = agent_client.post("/api/projects", json={"source": "local", "path": str(plain), "initGit": True})
    assert response.status_code == 201, response.text
    bad = agent_client.post("/api/projects", json={"source": "git", "url": "file:///etc"})
    assert bad.status_code == 400
    secret = agent_client.patch(f"/api/projects/{response.json()['id']}", json={"settings": {"env": {"API_TOKEN": "x"}}})
    assert secret.status_code == 400


def test_session_delete_removes_worktree_and_unused_branch(agent_client, fake, shop_repo):
    project = make_project(agent_client, shop_repo)
    session = agent_client.post(f"/api/projects/{project['id']}/sessions", json={"title": "Try"}).json()
    branches = subprocess.run(["git", "branch"], cwd=shop_repo, capture_output=True, text=True).stdout
    assert session["branch"] in branches
    assert agent_client.delete(f"/api/sessions/{session['id']}").status_code == 204
    branches = subprocess.run(["git", "branch"], cwd=shop_repo, capture_output=True, text=True).stdout
    assert session["branch"] not in branches

