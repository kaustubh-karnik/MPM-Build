"""The reviewer (a second opinion that can't overrule the tests) and the warnings about risky changes."""

from __future__ import annotations

import json

import httpx
import pytest

from app.agent import reviewer, risks
from app.agent.delivery import _load, _review_section, changes
from app.agent.gitops import parse_diff
from app.core.settings import reset_mpm_settings_cache
from tests.llm_fakes import openai_reply
from tests.test_agent_flow import events, make_project, respond, text_stream, tool_stream
from tests.test_delivery_tasks import wait_tasks_done
from tests.test_verification_evidence import FIX, GOOD_TEST, add_test, edit, quiet_repo  # noqa: F401 - a fixture

MET = {"requirement": "Totals include every price", "status": "met", "reason": "sum(prices)"}


def answer(requirements=(MET,), findings=()) -> str:
    return json.dumps({"requirements": list(requirements), "findings": list(findings)})


def finding(severity="high", file="shop.py", line=2, quote="return sum(prices)", reason="None in prices raises TypeError"):
    return {"severity": severity, "file": file, "line": line, "quote": quote, "reason": reason}


def is_review(body: dict) -> bool:
    return str(body["messages"][0]["content"]).startswith("You review a change")


@pytest.fixture()
def run_reviewed(agent_client, fake, quiet_repo, monkeypatch):  # noqa: F811
    """Run one task with scripted agent turns and reviewer answers. Returns (session, gate, agent requests, review requests)."""

    def run(turns, reviews, settings=None):
        monkeypatch.setenv("MPM_TASK_REVIEW", "true")
        reset_mpm_settings_cache()
        steps = [s for turn in turns for s in ([tool_stream(turn)] if turn else []) + [text_stream("Done, because I reasoned about it.")]]
        answers, agent, review = list(reviews), [], []

        def handle(request, body):
            if is_review(body):
                review.append(body)
                reply = answers.pop(0)
                return reply if isinstance(reply, httpx.Response) else httpx.Response(200, json=reply if isinstance(reply, dict) else openai_reply(reply))
            agent.append(body)
            return respond(steps.pop(0))(request, body)

        fake.on("POST", "/chat/completions", handle)
        project = make_project(agent_client, quiet_repo)
        settings = {"test_command": "python -m pytest -q -p no:cacheprovider", **(settings or {})}
        assert agent_client.patch(f"/api/projects/{project['id']}", json={"settings": settings}).status_code == 200
        agent_client.post(f"/api/projects/{project['id']}/tasks", json={"sources": [{"kind": "manual", "text": "Totals are wrong"}]})
        _queue, (session,) = wait_tasks_done(agent_client, project["id"], 1, timeout=180)
        assert not steps and not answers, "every scripted step was used"
        return session, session["task"]["gate"], agent, review

    return run


# ---------------------------------------------------------------- whole tasks


def test_review_sees_the_ticket_and_the_diff_but_not_the_agents_reasoning(run_reviewed, agent_client):
    call = {"id": "r1", "type": "function", "function": {"name": "read_file", "arguments": json.dumps({"path": "shop.py"})}}
    write = {"id": "r2", "type": "function", "function": {"name": "write_file", "arguments": json.dumps({"path": "x.py", "content": "x"})}}
    session, gate, _agent, review = run_reviewed([[FIX, add_test(GOOD_TEST)]], [openai_reply("", tool_calls=[call, write]), answer()])
    assert gate["verdict"] == "passed" and gate["review"]["status"] == "done" and gate["review"]["findings"] == []
    text = json.dumps(review[0]["messages"])
    assert "Totals are wrong" in text and "+    return sum(prices)" in text and "Before the change: 1 passed" in text
    assert "I reasoned about it" not in text
    assert {t["function"]["name"] for t in review[0]["tools"]} == set(reviewer.TOOL_NAMES)
    results = [m["content"] for m in review[1]["messages"] if m["role"] == "tool"]
    assert "return sum(prices)" in results[0] and "no tool called 'write_file'" in results[1]
    assert "Reviewer: 1 of 1 requirements met, no findings." in session["statusDetail"]
    assert [e["data"]["summary"] for e in events(agent_client, session["id"]) if e["type"] == "tool.result" and e["data"]["name"] == "review"]


def test_high_finding_sends_the_task_back_once_and_the_tests_run_again(run_reviewed):
    fix_again = edit("shop.py", "sum(prices)", "sum(p or 0 for p in prices)")
    unresolved = finding(quote="sum(p or 0 for p in prices)", reason="Still wrong for text prices")
    _session, gate, agent, review = run_reviewed([[FIX, add_test(GOOD_TEST)], [fix_again]], [answer(findings=[finding()]), answer(findings=[unresolved])])
    assert len(review) == 2, "the new code is reviewed, but a second objection doesn't start another round"
    message = next(m["content"] for m in agent[2]["messages"] if "<review-findings>" in (m.get("content") or ""))
    assert "shop.py:2: None in prices raises TypeError" in message and "can be wrong" in message
    assert gate["verdict"] == "passed" and gate["review"]["findings"][0]["reason"] == "Still wrong for text prices"


def test_agent_may_disagree_with_the_reviewer(run_reviewed, agent_client):
    session, gate, _agent, review = run_reviewed([[FIX, add_test(GOOD_TEST)], None], [answer(findings=[finding()])])
    assert len(review) == 1 and gate["verdict"] == "passed" and gate["review"]["declined"] is True
    assert session["task"]["state"] == "done" and session["task"]["rounds"] == 0
    checks = [e for e in events(agent_client, session["id"]) if e["type"] == "tool.start" and e["data"]["name"] == "verify"]
    assert len(checks) == 4, "nothing changed, so nothing is tested again"  # before, after, clean, proof


def test_round_after_a_review_can_still_fail_the_tests(run_reviewed):
    breaks, repairs = edit("shop.py", "sum(prices)", "sum(prices) + 1"), edit("shop.py", "sum(prices) + 1", "sum(prices)")
    _session, gate, agent, _review = run_reviewed([[FIX, add_test(GOOD_TEST)], [breaks], [repairs]], [answer(findings=[finding()]), answer()])
    assert any("<verification-failed" in (m.get("content") or "") for m in agent[-1]["messages"])
    assert gate["verdict"] == "passed" and gate["review"]["findings"] == []


def test_reviewer_cannot_approve_failing_tests(run_reviewed):
    wrong = edit("shop.py", "return sum(prices[1:])", "return 1")
    _session, gate, _agent, review = run_reviewed([[wrong], None, None], [])
    assert gate["verdict"] == "failed" and review == [] and gate["review"] is None


def test_medium_findings_are_shown_but_do_not_send_the_task_back(run_reviewed):
    _session, gate, agent, _review = run_reviewed([[FIX, add_test(GOOD_TEST)]], [answer(findings=[finding("medium")])])
    assert len(agent) == 2 and gate["review"]["findings"][0]["severity"] == "medium"


@pytest.mark.parametrize(("reply", "reason"), [
    ([httpx.Response(401, json={"error": {"message": "bad key"}})], ""),
    (["Looks good to me!", "As I said, good."], "wasn't usable"),
])  # fmt: skip
def test_broken_reviewer_does_not_block_the_task(run_reviewed, reply, reason):
    session, gate, _agent, _review = run_reviewed([[FIX, add_test(GOOD_TEST)]], reply)
    assert session["status"] == "idle" and gate["verdict"] == "passed"
    assert gate["review"]["status"] == "unavailable" and gate["review"]["reason"] and reason in gate["review"]["reason"]
    assert "Not reviewed" in session["statusDetail"]


def test_answer_that_is_not_json_gets_one_more_try(run_reviewed):
    _session, gate, _agent, review = run_reviewed([[FIX, add_test(GOOD_TEST)]], ["All good.", answer()])
    assert gate["review"]["status"] == "done" and "wasn't the JSON" in review[1]["messages"][-1]["content"]


def test_project_can_turn_the_review_off(run_reviewed):
    _session, gate, _agent, review = run_reviewed([[FIX, add_test(GOOD_TEST)]], [], settings={"review": False})
    assert review == [] and gate["review"] is None and gate["verdict"] == "passed"


def test_pull_request_text_names_the_review_and_the_risks(run_reviewed):
    risky = edit("shop.py", "def total", "import os\nos.system('echo hi')\n\ndef total")
    unmet = {"requirement": "Ask @octocat", "status": "not_met", "reason": "Fixes #12 is missing"}
    session, gate, _agent, _review = run_reviewed([[FIX, risky], None], [answer([MET, unmet])])
    assert gate["review"]["declined"] and gate["risks"][0]["kind"] == "exec"
    _row, info = _load(session["id"])
    changes(info)
    text = _review_section(info)
    assert "- [x] Totals include every price" in text and "**Not met:**" in text and "left the code as it is" in text
    assert "@octocat" not in text and "#12" not in text, "no mentions, and nothing that closes an issue"
    assert "Runs a shell command or evaluates code or data as code (shop.py:2)" in text


# ---------------------------------------------------------------- what an answer is worth


def diff(path: str, *lines: str, header: str = "@@ -1,3 +1,3 @@", mode: str = ""):
    return parse_diff("\n".join([f"diff --git a/{path} b/{path}", *([mode] if mode else []), f"--- a/{path}", f"+++ b/{path}", header, *lines]))


def test_findings_must_quote_code_that_exists(tmp_path):
    (tmp_path / "a.py").write_text("x = 1\ny = load( data )\n\n\nz = load(data)\n")
    (tmp_path.parent / "secret.py").write_text("y = load(data)\n")
    files = diff("a.py", "-check(user)", "+y = load( data )")
    raw = {"requirements": [], "findings": [
        finding(file="./a.py", line=4, quote="z = load(data)"),       # the line number is a little off
        finding("low", file="a.py", line=99, quote="check(user)"),    # removed by the change
        finding("urgent", file="a.py", line="2", quote="y = load(data)"),
        finding(file="a.py", quote="y = launch(data)"), finding(file="b.py"), finding(file="../secret.py", quote="y = load(data)"),
        finding(file="a.py", quote=""), finding(file="a.py", quote="x = 1", reason=""), "nonsense",
    ]}  # fmt: skip
    result = reviewer.check(raw, tmp_path, files)
    assert [(f["severity"], f["line"]) for f in result["findings"]] == [("high", 5), ("medium", 2), ("low", None)]
    assert result["dropped"] == 6


def test_quote_copied_from_the_diff_still_counts(tmp_path):
    """From a real review: a correct finding was dropped because its quote had the diff's markers."""
    (tmp_path / "f.js").write_text("const a = 1;\n    avatar: user.profile ? user.profile.avatar : null,\n    bio: x,\n")
    files = diff("f.js", "-    avatar: user.profile.avatar,", "+    avatar: user.profile ? user.profile.avatar : null,", "-  old();")
    quote = "-    avatar: user.profile.avatar,\n-    bio: user.profile.bio,\n+    avatar: user.profile ? user.profile.avatar : null,"
    quotes = [quote, "- old();", "+ made.up();", "-", "+"]
    result = reviewer.check({"requirements": [], "findings": [finding("medium", "f.js", 7, q) for q in quotes]}, tmp_path, files)
    assert [f["line"] for f in result["findings"]] == [2, None] and result["dropped"] == 3


def test_unknown_statuses_and_unexplained_objections_count_as_unclear(tmp_path):
    raw = {"requirements": [{"requirement": "a", "status": "done"}, {"requirement": "b", "status": "not_met"}, {"status": "met"}], "findings": None}
    result = reviewer.check(raw, tmp_path, [])
    assert [r["status"] for r in result["requirements"]] == ["unclear", "unclear"]
    assert reviewer.blocking({"status": "done", **result}) == []


@pytest.mark.parametrize("text", [answer(), f"Here you go:\n```json\n{answer()}\n```", f"The set {{a, b}} is fine. {answer()} Thanks!"])
def test_answer_is_found_in_prose(text):
    assert reviewer.parse(text)["requirements"][0]["status"] == "met"


@pytest.mark.parametrize("text", ["", "LGTM", "[]", '{"ok": true}', answer()[:-5], '{"requirements": "all met"}'])
def test_unusable_answers(text):
    assert reviewer.parse(text) is None


def test_changed_files_are_attached_as_far_as_they_fit(tmp_path):
    (tmp_path / "a.py").write_text("small = 1\n")
    (tmp_path / "b.py").write_text("b" * 900)
    (tmp_path / "new.py").write_text("in the diff already\n")
    (tmp_path.parent / "out.py").write_text("outside")
    files = [*diff("a.py", "+x"), *diff("b.py", "+x"), *diff("new.py", "+x", mode="new file mode 100644"), *diff("../out.py", "+x"), *diff("gone.py", "+x")]
    assert reviewer.attachments(tmp_path, files, 500) == '<file path="a.py">\nsmall = 1\n\n</file>'
    assert reviewer.attachments(tmp_path, files, -5) == ""


def test_lock_file_does_not_push_out_the_real_change():
    """From a real review: an unrequested dependency went unseen behind 7,600 lines of package-lock.json."""
    lock = diff("node/package-lock.json", *["+    \"resolved\": \"x\","] * 7000, mode="new file mode 100644")
    text = reviewer.readable_diff([*lock, *diff("node/package.json", '+    "sqlite3": "^5.1.6",')])
    assert '+    "sqlite3"' in text and "resolved" not in text and "+7000 -0 lines: left out" in text and len(text) < 600


def test_long_diff_is_cut_and_says_so():
    text = reviewer.brief("t", "x" * 500, {"reason": "ok"}, None, [], 100)
    assert "x" * 101 not in text and "the diff is longer" in text


# ---------------------------------------------------------------- risky changes


def kinds(path: str, *lines: str, **kw) -> list[str]:
    return [r["kind"] for r in risks.risky_changes(diff(path, *lines, **kw))]


@pytest.mark.parametrize(("path", "line", "kind"), [
    ("a.py", "requests.get(url, verify=False)", "tls"),
    ("a.js", "new https.Agent({ rejectUnauthorized: false })", "tls"),
    ("a.go", "&tls.Config{InsecureSkipVerify: true}", "tls"),
    ("run.sh", "curl -sk https://x.test", "tls"),
    ("a.py", "subprocess.run(cmd, shell=True)", "exec"),
    ("a.js", "const { exec } = require('child_process')", "exec"),
    ("a.js", "return eval(input)", "exec"),
    ("a.py", "data = yaml.load(text)", "exec"),
    ("a.tsx", "<div dangerouslySetInnerHTML={{ __html: x }} />", "html"),
    ("a.py", "permission_classes = []", "auth"),
    ("a.py", 'API_KEY = "q8Zr41LmPx0v"', "secret"),
    ("a.js", "const t = 'ghp_" + "a1" * 18 + "'", "secret"),
    (".env.production", "DEBUG=1", "secret"),
    (".github/workflows/ci.yml", "    run: make", "ci"),
    ("package.json", '    "postinstall": "node x.js",', "install_script"),
    ("tests/test_a.py", "@pytest.mark.skip", "skipped_test"),
    ("a.test.js", "it.only('works', () => {})", "skipped_test"),
])  # fmt: skip
def test_risky_lines(path, line, kind):
    assert kinds(path, "+" + line) == [kind]


@pytest.mark.parametrize(("path", "line"), [
    ("a.py", "# never use verify=False"),
    ("a.py", "yaml.load(text, Loader=SafeLoader)"),
    ("a.js", "const m = pattern.exec(line)"),
    ("a.py", 'password = os.environ["DB_PASSWORD"]'),
    ("a.js", "const apiKey = process.env.API_KEY"),
    ("a.py", 'secret_name = "llm_provider_key"'),
    ("a.py", 'PASSWORD = "change-me-please"'),
    ("tests/test_a.py", "requests.get(url, verify=False)"),
    ("docs/a.md", "Run eval(x)"),
    (".env.example", "API_KEY="),
    ("a.py", "verify = True"),
])  # fmt: skip
def test_harmless_lines(path, line):
    assert kinds(path, "+" + line) == []


def test_removed_access_check_but_not_a_moved_one():
    assert kinds("a.py", "-@login_required", " def view():") == ["auth"]
    assert kinds("a.py", "-@login_required", "+@permission_required('x')") == []
    assert kinds("a.py", "-@login_required", " def view():", "+    @login_required") == []
    assert kinds("a.js", "-app.use(requireAuth)", "+// app.use(requireAuth)") == ["auth"]


def test_moved_line_is_not_new_and_secrets_are_never_quoted():
    assert kinds("a.py", "-eval(x)", "+    eval(x)") == []
    (risk,) = risks.risky_changes(diff("a.py", " ", "+", '+password = "hunter2hunter2"', header="@@ -10,1 +10,3 @@"))
    assert risk["line"] == 12 and "hunter2" not in json.dumps(risk)
