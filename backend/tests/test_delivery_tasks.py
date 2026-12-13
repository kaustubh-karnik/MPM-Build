"""Phase 3: the verification gate, task mode and its queue, publishing to GitHub and following up on reviews."""

from __future__ import annotations

import json
import re
import subprocess
import time

import httpx
import pytest

from app.agent import verify
from app.agent.gitops import DiffHunk, FileDiff
from app.api.delivery import jql_for
from app.integrations import github as gh
from app.integrations.github import git_auth_env, parse_remote
from tests.llm_fakes import openai_reply
from tests.test_agent_flow import BUGGY, events, make_project, respond, text_stream, tool_stream, wait_idle

# ---------------------------------------------------------------- units: the gate


def run(outcome, failing=(), passed=None, failed=None, command="pytest"):
    return {"command": command, "outcome": outcome, "failingTests": list(failing), "passed": passed, "failed": failed}


def test_gate_verdicts():
    before = run("failed", ["t::a"], passed=5, failed=1)
    assert verify.evaluate(before, None, changed=0, command="pytest")["verdict"] == "no_changes"
    assert verify.evaluate(before, None, changed=2, command=None)["verdict"] == "unverified"

    fixed = verify.evaluate(before, run("passed", passed=6, failed=0), changed=1, command="pytest")
    assert fixed["verdict"] == "passed" and fixed["fixed"] == ["t::a"] and not fixed["retry"]

    broke = verify.evaluate(before, run("failed", ["t::a", "t::b"], passed=4, failed=2), changed=1, command="pytest")
    assert broke["verdict"] == "failed" and broke["newFailures"] == ["t::b"] and broke["retry"]

    still = verify.evaluate(before, run("failed", ["t::a"], passed=5, failed=1), changed=1, command="pytest")
    assert still["verdict"] == "failed" and still["retry"]

    partial = verify.evaluate(run("failed", ["a", "b"], failed=2), run("failed", ["b"], passed=1, failed=1), changed=1, command="pytest")
    assert partial["verdict"] == "passed" and partial["fixed"] == ["a"]

    infra = verify.evaluate(run("error"), run("error"), changed=1, command="pytest")
    assert infra["verdict"] == "infra" and not infra["retry"]
    broken_run = verify.evaluate(run("passed", passed=3), run("error"), changed=1, command="pytest")
    assert broken_run["verdict"] == "failed" and broken_run["retry"]
    assert verify.evaluate(before, run("aborted"), changed=1, command="pytest")["verdict"] == "infra"


def test_weakened_tests_flags_deleted_tests_and_assertions():
    diff = [
        FileDiff("tests/test_orders.py", None, "modified", 1, 3, [DiffHunk("@@", ["-    assert total == 90", "-    assert x", "+    pass"])]),
        FileDiff("tests/test_gone.py", None, "deleted", 0, 10),
        FileDiff("tests/test_new.py", None, "added", 3, 0),
        FileDiff("shop/orders.py", None, "modified", 1, 1, [DiffHunk("@@", ["-    assert x"])]),
    ]
    notes = verify.weakened_tests(diff)
    assert any("test_gone.py" in n for n in notes)
    assert any("test_orders.py lost 2" in n for n in notes)
    assert len(notes) == 2


def test_jql_for_search_box():
    assert "currentUser()" in jql_for("")
    assert jql_for("abc-12") == "key = ABC-12"
    assert jql_for("project = X ORDER BY created") == "project = X ORDER BY created"
    assert jql_for('login "fails"') == 'text ~ "login \\"fails\\"" ORDER BY updated DESC'


def test_parse_remote_and_auth_env_keep_the_token_out_of_argv():
    assert parse_remote("git@github.com:acme/shop.git").full_name == "acme/shop"
    assert parse_remote("https://github.com/acme/shop").full_name == "acme/shop"
    assert parse_remote("https://ghe.corp/acme/shop.git").host == "ghe.corp"
    assert parse_remote("/some/local/path") is None
    env = git_auth_env("ghp_secret", "github.com")
    assert env["GIT_CONFIG_KEY_0"] == "http.https://github.com/.extraHeader"
    assert "ghp_secret" not in json.dumps(env)  # base64 in a header, never a URL or argument


def test_publish_risk_always_asks_even_in_full_auto():
    from app.agent.permissions import decide

    rules = [{"tool": "*", "pattern": "*", "action": "allow"}]
    assert decide("open_pr", "publish", {}, "full_auto", rules).decision == "ask"


# ---------------------------------------------------------------- a fake GitHub


class FakeGitHub:
    def __init__(self):
        self.calls: list[tuple[str, str, dict]] = []
        self.pulls: dict[int, dict] = {}
        self.comments: dict[int, list[dict]] = {}
        self.review_comments: list[dict] = []

    def handler(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content) if request.content else {}
        path, method = request.url.path, request.method
        self.calls.append((method, path, body))
        if path == "/user":
            return httpx.Response(200, json={"login": "mpm-bot"}, headers={"x-oauth-scopes": "repo"})
        if path == "/repos/acme/shop/pulls" and method == "GET":
            head = request.url.params.get("head", "")
            return httpx.Response(200, json=[p for p in self.pulls.values() if f"acme:{p['head']}" == head and p["state"] == "open"])
        if path == "/repos/acme/shop/pulls" and method == "POST":
            number = 7 + len(self.pulls)
            pr = {"number": number, "html_url": f"https://github.com/acme/shop/pull/{number}", "state": "open",
                  "draft": body.get("draft", False), "head": body["head"], "base": body["base"], "title": body["title"], "body": body["body"]}  # fmt: skip
            self.pulls[number] = pr
            return httpx.Response(201, json=pr)
        if m := re.fullmatch(r"/repos/acme/shop/pulls/(\d+)", path):
            return httpx.Response(200, json=self.pulls[int(m[1])])
        if re.fullmatch(r"/repos/acme/shop/pulls/\d+/comments", path):
            return httpx.Response(200, json=self.review_comments if request.url.params.get("page") == "1" else [])
        if re.fullmatch(r"/repos/acme/shop/pulls/\d+/reviews", path):
            return httpx.Response(200, json=[])
        if m := re.fullmatch(r"/repos/acme/shop/issues/(\d+)/comments", path):
            number = int(m[1])
            if method == "POST":
                comment = {"id": 900 + len(self.calls), "body": body["body"], "user": {"login": "mpm-bot"}}
                self.comments.setdefault(number, []).append(comment)
                return httpx.Response(201, json=comment)
            return httpx.Response(200, json=self.comments.get(number, []) if request.url.params.get("page") == "1" else [])
        if m := re.fullmatch(r"/repos/acme/shop/issues/(\d+)", path):
            return httpx.Response(200, json={"number": int(m[1]), "title": "Coupon applied twice", "body": "Totals are too low with a coupon.",
                                             "html_url": f"https://github.com/acme/shop/issues/{m[1]}", "user": {"login": "alice"},
                                             "labels": [{"name": "bug"}], "comments": 0})  # fmt: skip
        if path == "/repos/acme/shop/issues":
            return httpx.Response(200, json=[
                {"number": 3, "title": "Coupon applied twice", "html_url": "https://github.com/acme/shop/issues/3", "state": "open", "labels": []},
                {"number": 4, "title": "A PR", "pull_request": {}, "state": "open"},
            ] if request.url.params.get("page") == "1" else [])  # fmt: skip
        return httpx.Response(404, json={"message": f"no fake for {method} {path}"})


@pytest.fixture()
def github(agent_client, monkeypatch, tmp_path):
    fake = FakeGitHub()
    gh.set_transport_override(httpx.MockTransport(fake.handler))
    remote = tmp_path / "remote.git"
    subprocess.run(["git", "init", "-q", "--bare", str(remote)], check=True)
    monkeypatch.setattr("app.agent.delivery.push_url", lambda ref: str(remote))
    connected = agent_client.put("/api/integrations/github", json={"token": "ghp_test_token_123456"})
    assert connected.status_code == 200, connected.text
    fake.remote = remote
    yield fake
    gh.set_transport_override(None)


@pytest.fixture()
def shop_with_origin(shop_repo):
    subprocess.run(["git", "remote", "add", "origin", "https://github.com/acme/shop.git"], cwd=shop_repo, check=True)
    return shop_repo


def wait_tasks_done(client, project_id, count, timeout=90):
    deadline = time.time() + timeout
    while time.time() < deadline:
        queue = client.get(f"/api/projects/{project_id}/tasks").json()
        sessions = [client.get(f"/api/sessions/{q['sessionId']}").json() for q in queue if q.get("sessionId")]
        if len(sessions) == count and all(s["status"] not in ("queued", "running") for s in sessions):
            return queue, sessions
        time.sleep(0.2)
    raise AssertionError(f"tasks not done: {queue}")


# ---------------------------------------------------------------- task mode


def test_task_runs_baseline_fixes_and_passes_the_gate(agent_client, fake, shop_repo):
    fake.on(
        "POST", "/chat/completions",
        respond(tool_stream([("edit_file", {"path": "shop/orders.py", "old_text": BUGGY, "new_text": ""})])),
        respond(text_stream("Removed the second discount in shop/orders.py.")),
    )  # fmt: skip
    project = make_project(agent_client, shop_repo)
    created = agent_client.post(f"/api/projects/{project['id']}/tasks", json={"sources": [{"kind": "manual", "text": "Coupon totals are wrong"}]})
    assert created.status_code == 201, created.text
    queue, (session,) = wait_tasks_done(agent_client, project["id"], 1)
    assert queue[0]["status"] == "started"
    assert session["kind"] == "task" and session["mode"] == "auto" and session["status"] == "idle"
    task = session["task"]
    assert task["state"] == "done" and task["rounds"] == 0
    assert task["baseline"]["outcome"] == "failed"
    assert task["gate"]["verdict"] == "passed" and task["gate"]["fixed"], task["gate"]
    assert "Verification passed" in session["statusDetail"]

    # The model saw the task rules and the baseline before working.
    first = fake.requests[0][1]["messages"]
    assert "# Autonomous task" in first[0]["content"]
    assert any("<baseline>" in (m.get("content") or "") for m in first)
    names = [e["data"]["arguments"]["label"] for e in events(agent_client, session["id"]) if e["type"] == "tool.start" and e["data"]["name"] == "verify"]
    assert names == ["Tests before any change", "Verification", "Verification in a fresh checkout"]
    assert task["gate"]["clean"]["status"] == "passed"
    assert task["gate"]["proof"]["level"] == "proven"  # a test that failed before passes now: nothing left to run


def test_failed_gate_feeds_evidence_back_then_passes(agent_client, fake, shop_repo):
    fake.on(
        "POST", "/chat/completions",
        respond(tool_stream([("edit_file", {"path": "shop/orders.py", "old_text": BUGGY, "new_text": "        # looked here\n" + BUGGY})])),
        respond(text_stream("Done, I think.")),
        respond(tool_stream([("edit_file", {"path": "shop/orders.py", "old_text": BUGGY, "new_text": ""})])),
        respond(text_stream("Actually fixed now.")),
    )  # fmt: skip
    project = make_project(agent_client, shop_repo)
    agent_client.post(f"/api/projects/{project['id']}/tasks", json={"sources": [{"kind": "manual", "text": "Fix coupons"}]})
    _queue, (session,) = wait_tasks_done(agent_client, project["id"], 1)
    assert session["task"]["rounds"] == 1 and session["task"]["gate"]["verdict"] == "passed"
    third = fake.requests[2][1]["messages"]
    assert any("<verification-failed" in (m.get("content") or "") for m in third)


def test_queue_runs_tasks_one_at_a_time_and_reuses_the_baseline(agent_client, fake, shop_repo):
    fake.on("POST", "/chat/completions", respond(text_stream("Nothing to change here.")), respond(text_stream("Nothing here either.")))
    project = make_project(agent_client, shop_repo)
    created = agent_client.post(
        f"/api/projects/{project['id']}/tasks",
        json={"sources": [{"kind": "manual", "text": "First task"}, {"kind": "manual", "text": "Second task"}]},
    ).json()
    assert len(created) == 2
    queue, sessions = wait_tasks_done(agent_client, project["id"], 2)
    assert all(s["task"]["gate"]["verdict"] == "no_changes" for s in sessions)
    first, second = sorted(sessions, key=lambda s: s["createdAt"])
    assert first["updatedAt"] <= second["createdAt"] or first["branch"] != second["branch"]
    assert first["baseCommit"] == second["baseCommit"]
    notices = [e["data"]["text"] for e in events(agent_client, second["id"]) if e["type"] == "notice"]
    assert any("cached test results" in n for n in notices)

    # A queued item can be cancelled; a started one can't.
    started = agent_client.delete(f"/api/tasks/{queue[0]['id']}")
    assert started.status_code == 400


def test_task_from_github_issue_and_issue_picker(agent_client, fake, github, shop_with_origin):
    fake.on("POST", "/chat/completions", respond(text_stream("Looked, nothing to change.")))
    project = make_project(agent_client, shop_with_origin)
    issues = agent_client.get(f"/api/projects/{project['id']}/github/issues").json()
    assert [i["number"] for i in issues] == [3]
    created = agent_client.post(f"/api/projects/{project['id']}/tasks", json={"sources": [{"kind": "github_issue", "number": 3}]})
    assert created.status_code == 201, created.text
    assert created.json()[0]["title"] == "#3 Coupon applied twice"
    _queue, (session,) = wait_tasks_done(agent_client, project["id"], 1)
    prompt = fake.requests[0][1]["messages"]
    assert any('<ticket source="GitHub issue acme/shop#3"' in (m.get("content") or "") for m in prompt)


def test_jira_connect_search_and_task_from_ticket(agent_client, fake, shop_repo):
    from app.integrations import jira

    seen: list[tuple[str, str, str]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append((request.method, request.url.path, request.url.params.get("jql", "")))
        if request.url.path == "/rest/api/2/myself":
            return httpx.Response(200, json={"displayName": "Dana"})
        if request.url.path == "/rest/api/3/search/jql":
            return httpx.Response(200, json={"issues": [{"key": "SHOP-9", "fields": {"summary": "Coupon broken", "status": {"name": "To Do"}}}]})
        if request.url.path == "/rest/api/2/issue/SHOP-9":
            return httpx.Response(200, json={"key": "SHOP-9", "fields": {"summary": "Coupon broken", "description": "Total too low.",
                                                                        "comment": {"comments": [{"author": {"displayName": "Eve"}, "body": "Since Monday"}]}}})  # fmt: skip
        return httpx.Response(404, json={"errorMessages": ["nope"]})

    jira.set_transport_override(httpx.MockTransport(handler))
    try:
        fake.on("POST", "/chat/completions", respond(text_stream("Checked; nothing to change.")))
        connected = agent_client.put("/api/integrations/jira", json={"url": "https://acme.atlassian.net", "email": "d@acme.test", "token": "jira-token-123"})
        assert connected.status_code == 200, connected.text
        found = agent_client.get("/api/integrations/jira/search", params={"q": "coupon"}).json()
        assert [i["key"] for i in found] == ["SHOP-9"]
        assert seen[-1][2] == 'text ~ "coupon" ORDER BY updated DESC'

        project = make_project(agent_client, shop_repo)
        created = agent_client.post(f"/api/projects/{project['id']}/tasks", json={"sources": [{"kind": "jira", "key": "shop-9"}]})
        assert created.status_code == 201, created.text
        assert created.json()[0]["title"] == "SHOP-9 Coupon broken"
        wait_tasks_done(agent_client, project["id"], 1)
        prompt = "\n".join(m.get("content") or "" for m in fake.requests[0][1]["messages"])
        assert '<ticket source="Jira ticket SHOP-9"' in prompt and "Since Monday" in prompt

        bad = agent_client.post(f"/api/projects/{project['id']}/tasks", json={"sources": [{"kind": "jira", "key": "not a key"}]})
        assert bad.status_code == 400
    finally:
        jira.set_transport_override(None)


# ---------------------------------------------------------------- publishing and review follow-up


def test_publish_opens_pr_then_follow_up_pushes_update(agent_client, fake, github, shop_with_origin):
    fake.on(
        "POST", "/chat/completions",
        respond(tool_stream([("edit_file", {"path": "shop/orders.py", "old_text": BUGGY, "new_text": ""})])),
        respond(text_stream("Fixed: the coupon discount was applied twice in shop/orders.py; all tests pass now.")),
        lambda _r, _b: httpx.Response(200, json=openai_reply("Fix coupon discount applied twice")),  # the commit message
        respond(tool_stream([("write_file", {"path": "NOTES.md", "content": "coupon fix\n"})])),
        respond(text_stream("Added the note the reviewer asked for.")),
    )  # fmt: skip
    project = make_project(agent_client, shop_with_origin)
    session = agent_client.post(f"/api/projects/{project['id']}/sessions", json={"message": "Coupon totals are wrong", "mode": "auto"}).json()
    session = wait_idle(agent_client, session["id"])
    sid = session["id"]

    preview = agent_client.get(f"/api/sessions/{sid}/publish").json()
    assert preview["problems"] == [] and preview["repo"] == "acme/shop" and preview["uncommitted"]
    assert [f["path"] for f in preview["files"]] == ["shop/orders.py"]
    assert "applied twice" in preview["body"]
    assert preview["commitMessage"] == "Fix coupon discount applied twice"

    published = agent_client.post(f"/api/sessions/{sid}/publish", json={"title": "Fix coupon", "body": preview["body"], "commitMessage": "Fix double coupon discount"})
    assert published.status_code == 200, published.text
    result = published.json()
    assert result["created"] and result["prNumber"] == 7
    pushed = subprocess.run(["git", "--git-dir", str(github.remote), "log", "--format=%s", session["branch"]], capture_output=True, text=True, check=True)
    assert pushed.stdout.splitlines()[0] == "Fix double coupon discount"
    assert github.pulls[7]["head"] == session["branch"] and github.pulls[7]["base"] == "main"
    assert agent_client.get(f"/api/sessions/{sid}").json()["delivery"]["prUrl"] == "https://github.com/acme/shop/pull/7"
    assert all("ghp_test_token" not in json.dumps(e) for e in events(agent_client, sid))

    # A reviewer comments; the user hands it to the agent, then pushes the update.
    github.review_comments = [{"id": 55, "body": "Please add a note.", "path": "shop/orders.py", "line": 3, "user": {"login": "bob"}, "created_at": "2026-01-01T00:00:00Z"}]
    pr = agent_client.get(f"/api/sessions/{sid}/pr").json()
    assert [c["id"] for c in pr["comments"]] == ["r55"] and not pr["comments"][0]["handled"]
    assert agent_client.post(f"/api/sessions/{sid}/pr/address", json={"commentIds": ["r55"]}).status_code == 200
    wait_idle(agent_client, sid)
    assert agent_client.get(f"/api/sessions/{sid}/pr").json()["comments"][0]["handled"]

    again = agent_client.post(f"/api/sessions/{sid}/publish", json={"commitMessage": "Add note"}).json()
    assert not again["created"] and again["prNumber"] == 7
    assert any("Pushed" in c["body"] for c in github.comments.get(7, []))
    assert len(github.pulls) == 1


def test_publish_explains_what_is_missing(agent_client, fake, shop_repo):
    fake.on("POST", "/chat/completions", respond(text_stream("Hello.")))
    project = make_project(agent_client, shop_repo)
    session = agent_client.post(f"/api/projects/{project['id']}/sessions", json={"message": "hi"}).json()
    wait_idle(agent_client, session["id"])
    preview = agent_client.get(f"/api/sessions/{session['id']}/publish").json()
    assert any("no GitHub remote" in p for p in preview["problems"])
    assert any("no changes" in p for p in preview["problems"])
    refused = agent_client.post(f"/api/sessions/{session['id']}/publish", json={})
    assert refused.status_code == 400
    assert agent_client.get(f"/api/sessions/{session['id']}/pr").status_code == 404


def test_git_env_is_only_sent_to_the_connected_host(agent_client, github):
    from app.integrations import store

    assert store.git_env_for("https://github.com/acme/shop.git")["GIT_CONFIG_KEY_0"].startswith("http.https://github.com/")
    assert store.git_env_for("https://evil.example/acme/shop.git") == {}
    assert store.git_env_for("git@github.com:acme/shop.git") == {}
    assert store.git_env_for("http://github.com/acme/shop.git") == {}


def test_queued_task_starts_once_when_two_processes_pick_it(agent_client, fake, shop_repo, monkeypatch):
    """The worker (a task just ended) and the API (one was just added) may start the queue at the same moment."""
    import threading
    import time

    from app.agent import tasks
    from app.db.models import AgentSession, TaskQueueItem
    from app.db.session import session_scope

    project = make_project(agent_client, shop_repo)
    with session_scope() as db:
        items = [TaskQueueItem(project_id=project["id"], title=t, prompt=t, source={"kind": "manual"}, status="queued") for t in ("a", "b")]
        db.add_all(items)
        db.flush()
        first, second = (i.id for i in items)
    create = tasks.create_session

    def slow_create(*args, **kwargs):  # making the worktree takes seconds in a real repository
        time.sleep(0.5)
        return create(*args, **kwargs)

    monkeypatch.setattr(tasks, "create_session", slow_create)
    started: list[str | None] = []
    threads = [threading.Thread(target=lambda i=i: started.append(tasks.start_item(i))) for i in (first, first, second)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    with session_scope() as db:
        assert db.query(AgentSession).filter_by(project_id=project["id"]).count() == 1, "one task at a time, and no task twice"
    assert sum(1 for s in started if s) == 1
