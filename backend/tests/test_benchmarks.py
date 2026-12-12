"""Benchmark snapshots: exported from real task sessions, replayable, tamper-evident."""

from __future__ import annotations

import json
from datetime import datetime, timedelta

from app import benchmarks
from app.db.models import AgentEvent
from app.db.session import session_scope
from tests.test_agent_flow import BUGGY, make_project, respond, text_stream, tool_stream
from tests.test_delivery_tasks import wait_tasks_done


def test_compact_events_merges_streams_and_trims_tool_output():
    t0 = datetime(2026, 12, 1, 10, 0, 0)

    def ev(n, type_, data):
        return AgentEvent(id=n, session_id="s", type=type_, data=data, created_at=t0 + timedelta(milliseconds=100 * n))

    rows = [
        ev(1, "assistant.delta", {"text": "Hel"}),
        ev(2, "assistant.delta", {"text": "lo"}),
        ev(3, "tool.start", {"callId": "c1", "name": "run_command", "arguments": {}}),
        ev(4, "tool.output", {"callId": "c1", "text": "a" * 20_000}),
        ev(5, "tool.output", {"callId": "c1", "text": "b" * 20_000}),
        ev(6, "tool.result", {"callId": "c1", "ok": True}),
        ev(7, "assistant.delta", {"text": "!"}),
    ]
    out = benchmarks.compact_events(rows)
    assert [e["type"] for e in out] == ["assistant.delta", "tool.start", "tool.output", "tool.result", "assistant.delta"]
    assert out[0]["data"]["text"] == "Hello" and out[0]["id"] == 2
    output = out[2]["data"]["text"]
    assert len(output) == benchmarks.MAX_TOOL_OUTPUT_CHARS and output.endswith("b" * 20_000)
    assert out[-1]["t"] == 600


def test_canonical_json_formats_numbers_like_javascript():
    cases = {1.0: "1", 0.25: "0.25", 123.5: "123.5", 1.2e-05: "0.000012", 1e-07: "1e-7", -0.5: "-0.5", 1e21: "1e+21", 2.5e22: "2.5e+22"}
    for value, js in cases.items():
        assert benchmarks.canonical_json(value) == js, value
    assert benchmarks.canonical_json({"b": [1, True, None], "a": "é\n"}) == '{"a":"é\\n","b":[1,true,null]}'


def test_redaction_hides_tokens_but_keeps_code():
    text = 'token ghp_abcdefghijklmnopqrstuvwxyz123456 and password = data.get("password")'
    redacted = benchmarks._redact({"x": [text]})["x"][0]
    assert "ghp_" not in redacted and 'password = data.get("password")' in redacted


def test_export_snapshot_from_a_real_task_run(agent_client, fake, shop_repo, tmp_path):
    fake.on(
        "POST", "/chat/completions",
        respond(tool_stream([("edit_file", {"path": "shop/orders.py", "old_text": BUGGY, "new_text": ""})])),
        respond(text_stream("Removed the second discount in shop/orders.py.")),
    )  # fmt: skip
    project = make_project(agent_client, shop_repo)
    created = agent_client.post(f"/api/projects/{project['id']}/tasks", json={"sources": [{"kind": "manual", "text": "Coupon totals are wrong"}]})
    assert created.status_code == 201, created.text
    wait_tasks_done(agent_client, project["id"], 1)

    with session_scope() as db:
        snapshot = benchmarks.build_snapshot(db, benchmarks.find_project(db, project["name"]), name="Shop smoke")

    assert snapshot["schema"] == benchmarks.SCHEMA and snapshot["id"] == "shop-smoke"
    assert snapshot["digest"] == benchmarks.digest(snapshot)
    summary = snapshot["summary"]
    assert summary["tasks"] == 1 and summary["passed"] == 1 and summary["passRate"] == 1.0
    assert summary["modelCalls"] == 2 and summary["toolCalls"] == 1
    assert summary["tokensReportedFor"] == 1 and snapshot["tasks"][0]["usage"]["tokensReported"] is True

    (task,) = snapshot["tasks"]
    assert task["task"]["gate"]["verdict"] == "passed"
    assert task["task"]["baseline"]["outcome"] == "failed"
    assert task["diff"]["files"][0]["path"] == "shop/orders.py" and task["diff"]["deletions"] >= 1
    types = [e["type"] for e in task["events"]]
    assert "tool.start" in types and "test.result" in types and "task" in types
    assert all(b["id"] > a["id"] for a, b in zip(task["events"], task["events"][1:], strict=False))

    # Editing the file changes its digest.
    tampered = json.loads(json.dumps(snapshot))
    tampered["summary"]["passed"] = 99
    assert benchmarks.digest(tampered) != snapshot["digest"]


def test_cli_export_writes_file_and_reports_missing_project(agent_client, fake, shop_repo, tmp_path, capsys):
    fake.on("POST", "/chat/completions", respond(text_stream("Nothing to do.")))
    project = make_project(agent_client, shop_repo)
    agent_client.post(f"/api/projects/{project['id']}/tasks", json={"sources": [{"kind": "manual", "text": "Check it"}]})
    wait_tasks_done(agent_client, project["id"], 1)

    out = tmp_path / "snap" / "run.json"
    assert benchmarks.main(["export", "--project", project["id"], "--name", "Run", "--out", str(out)]) == 0
    data = json.loads(out.read_text(encoding="utf-8"))
    assert data["tasks"][0]["task"]["gate"]["verdict"] == "no_changes"

    assert benchmarks.main(["export", "--project", "nope"]) == 1
    assert "No project" in capsys.readouterr().err


def test_collapse_lockfiles_keeps_headers_and_code():
    from app.benchmarks import collapse_lockfiles

    diff = (
        "diff --git a/node-service/package.json b/node-service/package.json\n"
        "--- a/node-service/package.json\n+++ b/node-service/package.json\n"
        "@@ -1,2 +1,3 @@\n {\n+  \"fuse.js\": \"^7.0.0\",\n }\n"
        "diff --git a/node-service/package-lock.json b/node-service/package-lock.json\n"
        "new file mode 100644\n--- /dev/null\n+++ b/node-service/package-lock.json\n"
        "@@ -0,0 +1,3 @@\n+{\n+  \"lockfileVersion\": 3\n+}\n\\ No newline at end of file\n"
    )
    text, collapsed = collapse_lockfiles(diff)
    assert collapsed == ["node-service/package-lock.json"]
    assert "lockfileVersion" not in text
    assert "+++ b/node-service/package-lock.json" in text
    assert '+  "fuse.js": "^7.0.0",' in text


def test_idle_gaps_are_capped_in_the_timeline():
    from datetime import datetime, timedelta
    from types import SimpleNamespace

    from app.benchmarks import IDLE_GAP_SECONDS, compact_events, idle_seconds

    t0 = datetime(2026, 1, 1, 12, 0, 0)
    rows = [
        SimpleNamespace(id=1, type="status", data={}, created_at=t0),
        SimpleNamespace(id=2, type="status", data={}, created_at=t0 + timedelta(seconds=30)),
        # errored, resumed three hours later
        SimpleNamespace(id=3, type="status", data={}, created_at=t0 + timedelta(hours=3, seconds=30)),
        SimpleNamespace(id=4, type="status", data={}, created_at=t0 + timedelta(hours=3, seconds=40)),
    ]
    events = compact_events(rows)
    assert [e["t"] for e in events] == [0, 30_000, 30_000 + IDLE_GAP_SECONDS * 1000, 40_000 + IDLE_GAP_SECONDS * 1000]
    assert idle_seconds(rows) == 3 * 3600 - IDLE_GAP_SECONDS
