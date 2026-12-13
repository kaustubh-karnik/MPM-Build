"""Confirming a pass: the tests in a clean environment, and a test that fails without the fix."""

from __future__ import annotations

import asyncio
import subprocess
from pathlib import Path

import pytest

from app.agent import gitops, verify
from app.agent.cleanroom import room_path
from app.agent.gitops import FileDiff
from app.core.settings import get_mpm_settings
from tests.test_agent_flow import events, make_project, respond, text_stream, tool_stream
from tests.test_delivery_tasks import run, wait_tasks_done

CODE = "def total(prices):\n    return sum(prices[1:])\n"
FIXED = "def total(prices):\n    return sum(prices)\n"
OLD_TEST = "from shop import total\n\ndef test_empty():\n    assert total([]) == 0\n"
GOOD_TEST = OLD_TEST + "\ndef test_counts_every_price():\n    assert total([1, 2]) == 3\n"
USELESS_TEST = OLD_TEST + "\ndef test_one():\n    assert total([0]) == 0\n"


@pytest.fixture()
def quiet_repo(tmp_path):
    """A bug that no test covers: everything passes before the change."""
    repo = tmp_path / "quiet"
    repo.mkdir()
    (repo / "shop.py").write_text(CODE)
    (repo / "test_shop.py").write_text(OLD_TEST)
    (repo / "README.md").write_text("# Shop\n")
    (repo / ".gitignore").write_text("__pycache__/\n.pytest_cache/\nlocal_*.py\n")
    (repo / "requirements.txt").write_text("pytest\n")
    for args in (["init", "-q", "-b", "main"], ["add", "-A"], ["-c", "user.name=t", "-c", "user.email=t@example.test", "commit", "-qm", "init"]):
        subprocess.run(["git", *args], cwd=repo, check=True)
    return repo


def write(path: str, content: str):
    return ("write_file", {"path": path, "content": content})


def edit(path: str, old: str, new: str):
    return ("edit_file", {"path": path, "old_text": old, "new_text": new})


FIX = edit("shop.py", "prices[1:]", "prices")


def run_task(client, fake, repo, *turns, settings: dict | None = None):
    responses = []
    for turn in turns:
        responses += [respond(tool_stream(turn)), respond(text_stream("Done."))]
    fake.on("POST", "/chat/completions", *responses)
    project = make_project(client, repo)
    settings = {"test_command": "python -m pytest -q -p no:cacheprovider", **(settings or {})}
    assert client.patch(f"/api/projects/{project['id']}", json={"settings": settings}).status_code == 200
    client.post(f"/api/projects/{project['id']}/tasks", json={"sources": [{"kind": "manual", "text": "Totals are wrong"}]})
    _queue, (session,) = wait_tasks_done(client, project["id"], 1, timeout=180)
    worktrees = get_mpm_settings().resolved_workspaces_dir / "worktrees"
    assert [p.name for p in worktrees.iterdir()] == [session["id"]]  # the clean checkout is gone
    labels = [e["data"]["arguments"]["label"] for e in events(client, session["id"])
              if e["type"] == "tool.start" and e["data"]["name"] == "verify"]  # fmt: skip
    return session, session["task"]["gate"], labels


def add_test(content: str):
    return edit("test_shop.py", OLD_TEST.split("\n", 2)[2], content.split("\n", 2)[2])


# ---------------------------------------------------------------- whole tasks


def test_new_test_that_catches_the_bug_is_proof(agent_client, fake, quiet_repo):
    _session, gate, labels = run_task(agent_client, fake, quiet_repo, [FIX, add_test(GOOD_TEST)])
    assert gate["verdict"] == "passed" and gate["clean"]["status"] == "passed"
    assert gate["proof"]["level"] == "proven", gate["proof"]
    assert gate["proof"]["tests"] == ["test_shop.py::test_counts_every_price"]
    assert labels[-1].startswith("Your tests on the original code")


def test_test_that_passes_either_way_is_not_proof(agent_client, fake, quiet_repo):
    _session, gate, _labels = run_task(agent_client, fake, quiet_repo, [FIX, add_test(USELESS_TEST)])
    assert gate["verdict"] == "passed" and gate["proof"]["level"] == "unproven"
    assert "also pass on the original code" in gate["proof"]["reason"]


def test_change_without_a_test_is_not_proven(agent_client, fake, quiet_repo):
    _session, gate, labels = run_task(agent_client, fake, quiet_repo, [FIX])
    assert gate["verdict"] == "passed" and gate["proof"]["level"] == "unproven"
    assert len(labels) == 3  # nothing to run against the original code


def test_file_that_git_ignores_fails_the_clean_check_and_the_agent_hears_why(agent_client, fake, quiet_repo):
    hidden = [write("local_rates.py", "RATE = 1\n"), edit("shop.py", CODE, "from local_rates import RATE\n\n" + FIXED)]
    session, gate, labels = run_task(agent_client, fake, quiet_repo, hidden, [edit("shop.py", "from local_rates import RATE\n\n", "")])
    assert session["task"]["rounds"] == 1 and gate["verdict"] == "passed"
    assert labels.count("Second run in a fresh checkout") == 1
    message = next(m["content"] for m in fake.requests[2][1]["messages"] if "<verification-failed" in (m.get("content") or ""))
    assert "not in a clean one" in message and "git ignores" in message and "local_rates" in message


def test_clean_check_can_be_turned_off(agent_client, fake, quiet_repo):
    _session, gate, labels = run_task(agent_client, fake, quiet_repo, [FIX, add_test(GOOD_TEST)], settings={"clean_verify": False})
    assert gate["verdict"] == "passed" and labels == ["Tests before any change", "Verification"]
    assert gate["clean"]["status"] == "skipped" and gate["proof"]["level"] == "unknown"


# ---------------------------------------------------------------- decisions


def diff(path: str, status: str = "modified", old_path: str | None = None) -> FileDiff:
    return FileDiff(path, old_path, status)


def test_when_the_clean_check_runs():
    skipped = verify.clean_check_skipped
    assert skipped(None, run("failed"), can_set_up=False) is None  # the tests ran in a new sandbox before, so they can again
    assert skipped(None, run("error"), can_set_up=True) is None
    assert "no setup command" in skipped(None, run("error"), can_set_up=False)
    assert skipped(True, run("error"), can_set_up=False) is None
    assert "Turned off" in skipped(False, run("passed"), can_set_up=True)


def test_tests_that_only_run_in_the_agents_sandbox_fail_the_gate():
    # The baseline couldn't run either, but the agent got them to run by installing something by hand.
    gate = verify.evaluate_clean(run("error"), run("error"), changed=1, command="pytest")
    assert gate["verdict"] == "failed" and gate["retry"] and "installed by hand" in gate["reason"]
    assert verify.evaluate_clean(run("passed", passed=1), run("aborted"), changed=1, command="pytest")["verdict"] == "infra"


def test_proof_that_needs_no_run():
    assert verify.proof_without_running({"fixed": ["t::a"]}, [diff("a.py")])["level"] == "proven"
    assert verify.proof_without_running({}, [diff("README.md"), diff("docs/a.rst", "added")])["level"] == "not_applicable"
    assert verify.proof_without_running({}, [diff("tests/test_a.py", "added")])["level"] == "not_applicable"
    assert verify.proof_without_running({}, [diff("a.py"), diff("tests/test_a.py", "deleted")])["level"] == "unproven"
    assert verify.proof_without_running({}, [diff("a.py"), diff("tests/test_a.py")]) is None


def proof(original: dict, output: str = "", baseline: dict | None = None, fixed: dict | None = None, paths=("api/tests/test_a.py",)):
    return verify.evaluate_proof(baseline or run("passed", passed=3), fixed or run("passed", passed=4), original, output, list(paths))["level"]


def test_proof_levels():
    new = "tests/test_a.py::test_new"
    assert proof(run("failed", [new], passed=3, failed=1)) == "proven"
    assert proof(run("passed", passed=4)) == "unproven"
    assert proof(run("aborted")) == "unknown"
    # It can't even load without the new code.
    assert proof(run("failed", ["tests/test_a.py"], passed=2, failed=0)) == "weak"
    assert proof(run("error")) == "weak"
    missing = f"FAILED {new} - ImportError: cannot import name 'discount' from 'shop'\n"
    assert proof(run("failed", [new], passed=3, failed=1), missing) == "weak"
    # Failed before as well, or a test nobody touched: says nothing about this fix.
    assert proof(run("failed", [new], passed=3, failed=1), baseline=run("failed", [new], passed=3, failed=1)) == "unproven"
    assert proof(run("failed", ["tests/test_other.py::test_flaky"], passed=3, failed=1)) == "unproven"
    # Jest prints no paths; cargo prints only counts.
    assert proof(run("failed", ["cart › adds tax"], passed=3, failed=1), paths=("web/cart.test.ts",)) == "proven"
    assert proof(run("failed", passed=3, failed=1), paths=("tests/a.rs",)) == "proven"


def test_manifests():
    assert verify.touches_manifest(["api/requirements-dev.txt"]) and verify.touches_manifest(["web/package.json"])
    assert not verify.touches_manifest(["src/package.py", "docs/requirements.md"])


# ---------------------------------------------------------------- git


def test_restore_paths_undoes_every_kind_of_change(quiet_repo, tmp_path, mpm_env):
    repo, tree = quiet_repo, tmp_path / "ws" / "s1"
    base = gitops.create_worktree(repo, tree, "mpm/x", "main")
    (tree / "shop.py").rename(tree / "store.py")
    (tree / "README.md").unlink()
    (tree / "requirements.txt").write_text("pytest\nrequests\n")
    (tree / "new.py").write_text("x = 1\n")
    (tree / "test_shop.py").write_text(GOOD_TEST)
    commit = gitops.snapshot_commit(tree)
    assert gitops.head_commit(tree) == base  # the session's branch doesn't move

    room = room_path(tree)
    gitops.add_detached_worktree(repo, room, commit)
    assert (room / "new.py").exists()
    files = gitops.parse_diff(gitops.diff_text(tree, base))
    _tests, other = verify.split_changes(files)
    gitops.restore_paths(room, base, other)
    assert (room / "shop.py").read_text() == CODE and (room / "README.md").exists()
    assert not (room / "store.py").exists() and not (room / "new.py").exists()
    assert "requests" not in (room / "requirements.txt").read_text()
    assert "test_counts_every_price" in (room / "test_shop.py").read_text()
    gitops.remove_worktree(repo, room)
    assert not room.exists() and (tree / "new.py").exists()


# ---------------------------------------------------------------- with services


@pytest.mark.parametrize("clean_passes", [True, False])
def test_with_services_the_clean_run_decides(monkeypatch, clean_passes):
    """Rows left in the session's database can fail good code there."""
    from contextlib import asynccontextmanager

    from app.agent import loop
    from app.agent.cleanroom import Room
    from tests.test_sandbox_lifecycle import FakeDockerSandbox, _agent

    agent = _agent(monkeypatch, FakeDockerSandbox("c1", ["c1"], set()), {}, "c1")
    agent.sandbox = FakeDockerSandbox("c1", ["c1"], set())
    agent.info.project_settings = {"services": [{"name": "postgres"}], "setup_command": "npm ci"}
    agent.info.task = {"baseline": run("passed", passed=2, failed=0)}
    rooms = []

    @asynccontextmanager
    async def clean_room(*_args):
        rooms.append(Room(FakeDockerSandbox("v", ["v"], set()), Path(".")))
        yield rooms[-1]

    async def check(call_id, command, label, room=None):
        failing = ["t.py::test_new"] if call_id.startswith("proof") or not clean_passes else []
        return run("failed" if failing else "passed", failing, passed=2, failed=len(failing)), "output"

    monkeypatch.setattr(loop, "clean_room", clean_room)
    monkeypatch.setattr(agent, "_run_check", check)
    monkeypatch.setattr(loop.gitops, "snapshot_commit", lambda _tree: "abc")
    monkeypatch.setattr(loop.gitops, "restore_paths", lambda *_args: None)
    here = verify.evaluate(agent.info.task["baseline"], run("failed", ["t.py::test_old"], passed=2, failed=1), changed=2, command="pytest")
    assert here["verdict"] == "failed"
    gate, _output = asyncio.run(agent._confirm(here, [diff("a.py"), diff("tests/t.py")], "pytest", "", 1))
    if clean_passes:
        assert gate["verdict"] == "passed" and not gate["retry"] and gate["newFailures"] == []
        assert gate["after"]["outcome"] == "passed" and gate["proof"]["level"] == "proven"
        assert len(rooms) == 2  # the proof run got its own database
    else:
        assert gate["verdict"] == "failed" and "pass in your sandbox" not in gate["reason"]
