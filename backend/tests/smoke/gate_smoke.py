"""Tries to take over the machine from inside the worker, through the real Docker gate. CI runs it with:

    docker compose exec -T worker python - < backend/tests/smoke/gate_smoke.py
"""

import asyncio
import copy
import os
import shutil
import subprocess
from pathlib import Path

from app.agent import gitops
from app.agent.sandbox import _docker_client, sandbox_for

ID = "gate-smoke"
REPO, EVIL = Path("/projects/gate-smoke"), Path("/projects/gate-smoke-evil")


async def main() -> None:
    for path in (REPO, EVIL):
        path.unlink() if path.is_symlink() else shutil.rmtree(path, ignore_errors=True)
    REPO.mkdir()
    git = ["git", "-c", "user.name=ci", "-c", "user.email=ci@example.test"]
    for args in (["init", "-q", "-b", "main"], ["commit", "-q", "--allow-empty", "-m", "init"]):
        subprocess.run([*git, *args], cwd=REPO, check=True)
    worktree = Path("/workspaces/worktrees") / ID
    gitops.create_worktree(REPO, worktree, f"mpm/{ID}", "main")
    box = await sandbox_for(ID, {}, worktree=worktree, repo_path=REPO)

    # What MPM really sends, to change one thing at a time.
    sent: list[dict] = []
    create = box._create

    async def record(client, name, body, what):
        sent.append(copy.deepcopy(body))
        return await create(client, name, body, what)

    box._create = record
    try:
        result = await box.exec("id -u; git log -1 --format=%s", cwd=worktree)
        assert result.exit_code == 0 and result.output.split() == ["1000", "init"], result

        async with _docker_client() as client:

            async def refused(what: str, method: str, path: str, status: int = 403, **kwargs) -> None:
                response = await client.request(method, path, **kwargs)
                assert response.status_code == status, f"{what}: HTTP {response.status_code} {response.text[:300]}"
                print(f"refused: {what}")

            def changed(**host) -> dict:
                body = copy.deepcopy(sent[0])
                body["HostConfig"].update(host)
                return body

            def bind(source: str) -> list[dict]:
                return [{"Type": "bind", "Source": source, "Target": "/x", "ReadOnly": True}]

            new = "/containers/create?name=mpm-sandbox-evil"
            projects = os.environ["MPM_HOST_PROJECTS_DIR"].rstrip("/")
            EVIL.symlink_to("/")
            await refused("a privileged container", "POST", new, json=changed(Privileged=True))
            await refused("the host's files", "POST", new, json=changed(Mounts=bind("/")))
            await refused("the Docker socket", "POST", new, json=changed(Mounts=bind("/var/run/docker.sock")))
            await refused("the host's files through a symlink", "POST", new, json=changed(Mounts=bind(f"{projects}/{EVIL.name}/etc")))
            await refused("the host's network", "POST", new, json=changed(NetworkMode="host"))
            await refused("root in the sandbox", "POST", f"/containers/{box.container_id}/exec", json={"Cmd": ["id"], "User": "0"})
            await refused("building an image", "POST", "/build")
            project = os.environ["MPM_SANDBOX_NETWORK"].removesuffix("_sandboxes")
            for service in ("postgres", "docker-gate", "api"):
                await refused(f"MPM's own {service}", "GET", f"/containers/{project}-{service}-1/json", status=404)
            listed = (await client.get("/containers/json", params={"all": "true"})).json()
            assert {c["Labels"].get("mpm.install") for c in listed} == {project}, listed
            info = (await client.get(f"/containers/{box.container_id}/json")).json()
            assert info["Config"]["Labels"]["mpm.install"] == project and not info["HostConfig"]["Privileged"]

        # A cancelled or timed-out command still has to be killed through the gate.
        slow = await box.exec("sleep 303", cwd=worktree, timeout=2)
        assert slow.timed_out, slow
        left = await box.exec("ps -eo args | grep -c '^sleep 303' || true", cwd=worktree)
        assert left.output.strip() == "0", left
    finally:
        if EVIL.is_symlink():
            EVIL.unlink()
        await box.stop()
        gitops.remove_worktree(REPO, worktree, delete_branch=f"mpm/{ID}")
        shutil.rmtree(REPO, ignore_errors=True)
    print("docker gate: ok")


asyncio.run(main())
