"""Real-Docker check of project services. CI runs it inside the worker container:

    docker compose exec -T worker python - < backend/tests/smoke/services_smoke.py
"""

import asyncio
import json
import shutil
import subprocess
from pathlib import Path

from app.agent import gitops
from app.agent.projects import clean_settings
from app.agent.sandbox import SandboxEnvironmentError, _docker_client, sandbox_for
from app.db.models import AgentSession, Project
from app.db.session import session_scope

REPO = Path("/workspaces/repos/services-smoke")
TESTS = """
import os, psycopg, redis

def test_database():
    with psycopg.connect(os.environ["DATABASE_URL"]) as db:
        db.execute("create table if not exists t (x int)")
        db.execute("insert into t values (1)")

def test_compose_style_host_name():
    psycopg.connect(host="postgres", user="postgres", password="mpm").close()

def test_cache():
    assert redis.Redis.from_url(os.environ["REDIS_URL"]).ping()
"""
SERVICES = {"services": [{"image": "postgres:16-alpine"}, {"image": "redis:7-alpine"}]}
COUNT = """python -c "import os, psycopg; print(psycopg.connect(os.environ['DATABASE_URL']).execute('select count(*) from t').fetchone()[0])" """


def git(*args: str) -> None:
    subprocess.run(["git", "-c", "user.name=ci", "-c", "user.email=ci@example.test", *args], cwd=REPO, check=True)


async def open_session(name: str, settings: dict):
    worktree = Path("/workspaces/worktrees") / name
    gitops.create_worktree(REPO, worktree, f"mpm/{name}", "main")
    with session_scope() as db:  # or the janitor takes the containers for orphans
        db.add(AgentSession(id=name, project_id="services-smoke", status="running", worktree_path=str(worktree),
                            branch=f"mpm/{name}", base_commit="x"))  # fmt: skip
    return await sandbox_for(name, clean_settings(settings), worktree=worktree, repo_path=REPO), worktree


async def main() -> None:
    shutil.rmtree(REPO, ignore_errors=True)
    REPO.mkdir(parents=True)
    (REPO / "test_services.py").write_text(TESTS)
    git("init", "-q", "-b", "main")
    git("add", "-A")
    git("commit", "-qm", "init")
    with session_scope() as db:
        db.add(Project(id="services-smoke", name="services-smoke", source="git", repo_path=str(REPO), base_branch="main"))
    boxes = []
    try:
        first, tree = await open_session("smoke-a-session", SERVICES)
        boxes.append((first, tree))

        async def run(command: str, box=first, cwd=tree):
            result = await box.exec(command, cwd=cwd, timeout=300)
            print(f"$ {command[:90]}\n{result.output.strip()[-400:]}")
            return result

        assert (await run("pip install -q 'psycopg[binary]' redis")).exit_code == 0
        assert (await run("python -m pytest -q")).exit_code == 0
        async with _docker_client() as client:
            await client.post(f"/containers/{first.container_id}/stop", params={"t": 1})
        assert (await run(COUNT)).output.strip().endswith("1"), "data was lost when the sandbox restarted"

        second, other_tree = await open_session("smoke-b-session", {})
        boxes.append((second, other_tree))
        address = (await run("hostname -I")).output.split()[0]
        probe = f"timeout 5 bash -c 'exec 3<>/dev/tcp/{address}/5432' 2>/dev/null && echo REACHABLE || echo blocked"
        assert (await run(probe, second, other_tree)).output.strip() == "blocked", "sessions can reach each other's services"
        online = await run("curl -sS -o /dev/null -w '%{http_code}' https://pypi.org/simple/pip/", second, other_tree)
        assert online.output.strip() == "200", "the sandbox lost internet access"

        offline, offline_tree = await open_session("smoke-c-session", {**SERVICES, "network": "off"})
        boxes.append((offline, offline_tree))
        assert (await run("exec 3<>/dev/tcp/127.0.0.1/5432 && echo ok", offline, offline_tree)).output.strip() == "ok"

        broken, broken_tree = await open_session("smoke-d-session", {
            "services": [{"image": "postgres:16-alpine", "env": {"POSTGRES_INITDB_ARGS": "--nope"}}]})  # fmt: skip
        boxes.append((broken, broken_tree))
        try:
            await broken.ensure_started()
        except SandboxEnvironmentError as exc:
            assert "nope" in str(exc), exc
        else:
            raise AssertionError("a service that can't start wasn't reported")
    finally:
        for box, worktree in boxes:
            await box.stop()
            gitops.remove_worktree(REPO, worktree)
        with session_scope() as db:
            db.delete(db.get(Project, "services-smoke"))
        shutil.rmtree(REPO, ignore_errors=True)
    async with _docker_client() as client:
        filters = json.dumps({"label": ["mpm.purpose=session"]})
        left = (await client.get("/containers/json", params={"all": "true", "filters": filters})).json()
    assert not [c for c in left if "smoke-" in c["Labels"]["mpm.session"]], left
    print("services smoke test passed")


asyncio.run(main())
