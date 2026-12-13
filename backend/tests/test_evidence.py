"""The evidence file: it describes the code that was tested, matches what is published, and leaks nothing."""

from __future__ import annotations

import hashlib
import json
import subprocess

from app.agent import evidence
from app.agent.sandbox import DockerSandbox, SandboxSpec, describe_environment
from tests.test_agent_flow import make_project, respond, text_stream, tool_stream
from tests.test_delivery_tasks import BUGGY, github, shop_with_origin, wait_tasks_done  # noqa: F401 - fixtures
from tests.test_verification_evidence import FIX, GOOD_TEST, add_test, edit, quiet_repo, run_task  # noqa: F401


def get(client, session_id):
    response = client.get(f"/api/sessions/{session_id}/evidence")
    assert response.status_code == 200, response.text
    return response


def test_evidence_records_every_run_of_the_tests(agent_client, fake, quiet_repo):  # noqa: F811
    wrong = edit("shop.py", "return sum(prices[1:])", "return 1")
    fix = edit("shop.py", "return 1", "return sum(prices)")
    session, gate, labels = run_task(agent_client, fake, quiet_repo, [wrong], [fix, add_test(GOOD_TEST)])
    response = get(agent_client, session["id"])
    assert f'filename="mpm-evidence-{session["id"][:12]}.json"' in response.headers["content-disposition"]
    record = response.json()
    assert record["schema"] == "mpm-evidence/1" and record["environment"] == {"driver": "local"}
    assert record["code"]["baseCommit"] == session["baseCommit"] and [f["path"] for f in record["code"]["files"]] == ["shop.py", "test_shop.py"]
    assert record["result"]["verdict"] == "passed" and record["result"]["recoveryRounds"] == 1
    assert [c["step"] for c in record["checks"]] == labels, "also the round that failed"
    assert [c["outcome"] for c in record["checks"]] == ["passed", "failed", "passed", "passed", "failed"]  # the last: on the original code
    assert record["proof"] == gate["proof"] and record["cleanEnvironment"]["status"] == "passed"
    assert record["agent"]["models"][0]["answers"] == 4 and record["commands"]["test"].startswith("python -m pytest")


def test_published_commit_is_the_tested_code(agent_client, fake, github, shop_with_origin):  # noqa: F811
    fake.on(
        "POST", "/chat/completions",
        respond(tool_stream([("edit_file", {"path": "shop/orders.py", "old_text": BUGGY, "new_text": ""})])), respond(text_stream("Fixed the coupon.")),
    )  # fmt: skip
    project = make_project(agent_client, shop_with_origin)
    agent_client.patch(f"/api/projects/{project['id']}", json={"settings": {"test_command": "python -m pytest -q -p no:cacheprovider"}})
    agent_client.post(f"/api/projects/{project['id']}/tasks", json={"sources": [{"kind": "manual", "text": "Coupon totals are wrong"}]})
    _queue, (session,) = wait_tasks_done(agent_client, project["id"], 1, timeout=180)
    file = get(agent_client, session["id"])
    tree = file.json()["code"]["tree"]
    preview = agent_client.get(f"/api/sessions/{session['id']}/publish").json()
    assert tree in preview["body"] and hashlib.sha256(file.content).hexdigest() in preview["body"]
    assert not any("changed after" in w for w in preview["warnings"])
    published = agent_client.post(f"/api/sessions/{session['id']}/publish", json={"title": "Fix", "body": preview["body"], "commitMessage": "Fix"})
    assert published.status_code == 200, published.text
    pushed = subprocess.run(["git", "--git-dir", str(github.remote), "rev-parse", session["branch"] + "^{tree}"], capture_output=True, text=True, check=True)
    assert pushed.stdout.strip() == tree
    assert get(agent_client, session["id"]).content == file.content, "publishing doesn't change the file"


def test_code_changed_after_the_verification_is_called_out(agent_client, fake, quiet_repo):  # noqa: F811
    session, _gate, _labels = run_task(agent_client, fake, quiet_repo, [FIX, add_test(GOOD_TEST)])
    reverted = agent_client.post(f"/api/sessions/{session['id']}/diff/revert", json={"path": "test_shop.py"})
    assert reverted.status_code == 200, reverted.text
    preview = agent_client.get(f"/api/sessions/{session['id']}/publish").json()
    assert preview["warnings"][0] == "The code changed after the verification, so its result doesn't cover: test_shop.py."
    assert preview["warnings"][0] in preview["body"] and "SHA-256" not in preview["body"]


def test_chat_sessions_have_no_evidence_and_the_file_needs_a_login(agent_client, fake, quiet_repo):  # noqa: F811
    fake.on("POST", "/chat/completions", respond(text_stream("Hi.")))
    project = make_project(agent_client, quiet_repo)
    session = agent_client.post(f"/api/projects/{project['id']}/sessions", json={"title": "chat"}).json()
    assert agent_client.get(f"/api/sessions/{session['id']}/evidence").status_code == 404
    agent_client.cookies.clear()
    assert agent_client.get(f"/api/sessions/{session['id']}/evidence").status_code == 401


def test_environment_names_variables_without_their_values():
    spec = SandboxSpec(session_id="s", image="node:20", env={"DB_PASSWORD": "hunter2hunter2"}, services=[{"name": "db", "image": "postgres:16", "env": {"POSTGRES_PASSWORD": "hunter2hunter2"}}])
    out = describe_environment(DockerSandbox(spec))
    assert out["variables"] == ["DB_PASSWORD"] and out["services"] == [{"name": "db", "image": "postgres:16"}]
    assert "hunter2" not in json.dumps(out)


def test_tokens_are_removed_and_check_history_is_bounded():
    token = "ghp_" + "a1" * 15
    assert token not in json.dumps(evidence._redact({"review": {"findings": [{"reason": f"uses {token}"}]}}))
    task: dict = {}
    for n in range(60):
        evidence.add_check(task, f"run {n}", {"outcome": "failed", "failingTests": [str(i) for i in range(500)]})
    assert len(task["checks"]) == evidence.MAX_CHECKS and task["checks"][-1]["step"] == "run 59"
    assert len(task["checks"][0]["failingTests"]) == 100 and task["checks"][0]["failingTestsTotal"] == 500
