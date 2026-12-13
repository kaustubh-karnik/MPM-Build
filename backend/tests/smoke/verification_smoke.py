"""Real-Docker check of the verification gate. CI runs it inside the worker container:

    docker compose exec -T worker python - < backend/tests/smoke/verification_smoke.py

Plays the agent's part by hand: a change that only works in the sandbox it was made in must fail, and the same
change with its dependency declared must pass, with the fix proven against a real database.
"""

import asyncio
import json
import shutil
import subprocess
from pathlib import Path

from app.agent import gitops, store
from app.agent.loop import Agent
from app.agent.projects import clean_settings
from app.agent.sandbox import _docker_client
from app.db.models import AgentSession, Project
from app.db.session import session_scope

ID = "verification-smoke"
REPO, TREE = Path(f"/workspaces/repos/{ID}"), Path(f"/workspaces/worktrees/{ID}")
CODE = """import os, psycopg

def save(order):
    with psycopg.connect(os.environ["DATABASE_URL"]) as db:
        db.execute("create table if not exists orders (id int primary key, total int)")
        db.execute("insert into orders values (%s, %s)", (order["id"], order["total"]))
        return db.execute("select total from orders where id = %s", (order["id"],)).fetchone()[0] - 1
"""
OLD_TEST = "from orders import save\n\ndef test_save():\n    assert save({'id': 1, 'total': 5}) < 6\n"
NEW_TEST = OLD_TEST + "\ndef test_total_is_kept():\n    assert save({'id': 2, 'total': 5}) == 5\n"
SETTINGS = {
    "services": [{"image": "postgres:16-alpine"}], "setup_command": "pip install -q -r requirements.txt",
    "test_command": "python -m pytest -q",
}  # fmt: skip


def git(*args: str) -> None:
    subprocess.run(["git", "-c", "user.name=ci", "-c", "user.email=ci@example.test", *args], cwd=REPO, check=True)


class Sink:
    async def emit(self, kind: str, data: dict) -> int:
        if kind == "notice":
            print("  ·", data["text"])
        elif kind == "tool.result":
            print(f"  [{data['name']}] {data['summary']}")
        return 0

    async def flush(self) -> None: ...


async def main() -> None:
    shutil.rmtree(REPO, ignore_errors=True)
    REPO.mkdir(parents=True)
    (REPO / "orders.py").write_text(CODE)
    (REPO / "test_orders.py").write_text(OLD_TEST)
    (REPO / "requirements.txt").write_text("psycopg[binary]\n")
    git("init", "-q", "-b", "main")
    git("add", "-A")
    git("commit", "-qm", "init")
    base = gitops.create_worktree(REPO, TREE, f"mpm/{ID}", "main")
    with session_scope() as db:
        db.add(Project(id=ID, name=ID, source="git", repo_path=str(REPO), base_branch="main", settings=clean_settings(SETTINGS)))
        db.add(AgentSession(id=ID, project_id=ID, status="running", kind="task", mode="auto", task={}, worktree_path=str(TREE),
                            branch=f"mpm/{ID}", base_commit=base))  # fmt: skip
    agent = Agent(store.load_info(ID), Sink())
    try:
        await agent._ensure_sandbox()
        await agent.task_baseline()
        assert agent.info.task["baseline"]["outcome"] == "passed", agent.info.task

        print("A package installed by hand:")
        assert (await agent.sandbox.exec("pip install -q python-slugify", cwd=TREE)).exit_code == 0
        (TREE / "orders.py").write_text("import slugify\n" + CODE.replace(" - 1", ""))
        (TREE / "test_orders.py").write_text(NEW_TEST)
        # In the agent's own database test_save now trips over the row the baseline left: only the clean run can tell.
        assert await agent.verify_task() is True, "an undeclared dependency passed the gate"
        gate = agent.info.task["gate"]
        assert gate["verdict"] == "failed" and gate["clean"]["status"] == "failed", gate

        print("The same, declared:")
        (TREE / "requirements.txt").write_text("psycopg[binary]\npython-slugify\n")
        assert await agent.verify_task() is False
        gate = agent.info.task["gate"]
        print(json.dumps({k: gate[k] for k in ("verdict", "clean", "proof")}, indent=1)[:900])
        assert gate["verdict"] == "passed" and gate["clean"]["status"] == "passed"
        # Not test_save as well: leftover rows would make that one fail, and look like proof.
        assert gate["proof"]["level"] == "proven" and gate["proof"]["tests"] == ["test_orders.py::test_total_is_kept"], gate["proof"]
        assert not TREE.with_name(f"{ID}-verify").exists()
        async with _docker_client() as client:
            filters = json.dumps({"label": [f"mpm.session={ID}", "mpm.purpose=verify"]})
            assert (await client.get("/containers/json", params={"all": "true", "filters": filters})).json() == []
    finally:
        await agent.sandbox.stop()
        gitops.remove_worktree(REPO, TREE)
        with session_scope() as db:
            db.delete(db.get(Project, ID))
        shutil.rmtree(REPO, ignore_errors=True)
    print("verification smoke test passed")


asyncio.run(main())
