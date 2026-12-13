"""The restricted network with real Docker and the real internet. CI runs it with:

    docker compose exec -T worker python - < backend/tests/smoke/egress_smoke.py
"""

import asyncio
from pathlib import Path

from app.agent.sandbox import DockerSandbox, SandboxSpec
from app.agent.services import clean_services
from app.core.settings import get_mpm_settings
from app.db.models import AgentSession, Project
from app.db.session import session_scope

ID = "egress-smoke"
TREE = Path("/workspaces/worktrees") / ID
P = 47128

# (what, command, exit code 0 expected, text expected in the output)
CHECKS = [
    ("pip", "pip install -q --target /tmp/py six && ls /tmp/py", True, "six.py"),
    ("uv", "uv pip install -q --target /tmp/uv six && ls /tmp/uv", True, "six.py"),
    ("npm", "mkdir -p /tmp/n && cd /tmp/n && npm init -y >/dev/null && npm install --silent left-pad && ls node_modules", True, "left-pad"),
    ("go", "mkdir -p /tmp/g && cd /tmp/g && printf 'module x\\ngo 1.19\\n' > go.mod && go get golang.org/x/text@v0.14.0 && cat go.mod", True, "golang.org/x/text"),
    ("a service is reached directly", "python -c \"import urllib.request as u; u.urlopen('http://redis:6379', timeout=5)\" 2>&1 | tail -1", True, "http.client."),
    ("an admin's extra site", "curl -sS -o /dev/null -w '%{http_code}' https://example.com", True, "200"),
    ("another site", "curl -sS https://example.org", False, "example.org is not on this project's list"),
    ("a hidden error is still explained", "curl -s https://www.example.org >/dev/null 2>&1; true", True, "blocked by this project's network limit"),
    ("a code host", "git ls-remote https://github.com/git/git HEAD", False, "github.com is not on"),
    ("no way around the proxy", "curl -sS --noproxy '*' -m 5 https://pypi.org", False, ""),
    ("no way around it by address", "timeout 5 bash -c 'exec 3<>/dev/tcp/1.1.1.1/443'", False, ""),
    ("no DNS", "getent hosts example.com", False, ""),
    ("cloud metadata", "curl -sS -m 5 -p https://169.254.169.254/", False, "IP addresses are not allowed"),
    ("plain http", "curl -sS -m 5 -f http://pypi.org/", False, "only https"),
    ("no network card", "ls /sys/class/net", True, "lo"),
    (
        "a package site's address for another site",
        "timeout 10 python -c \"import socket, ssl\n"
        f"s = socket.create_connection(('127.0.0.1', {P})); s.sendall(b'CONNECT pypi.org:443 HTTP/1.1\\r\\n\\r\\n'); print(s.recv(200))\n"
        "c = ssl.create_default_context(); c.check_hostname = False; c.verify_mode = ssl.CERT_NONE\n"
        "c.wrap_socket(s, server_hostname='www.python.org'); print('REACHED')\"",
        False, "200 Connection",
    ),
    ("the proxy's socket isn't visible", "ls /egress", False, ""),
]  # fmt: skip


async def main() -> None:
    TREE.mkdir(parents=True, exist_ok=True)
    with session_scope() as db:  # or the janitor takes the containers for orphans
        db.add(Project(id=ID, name=ID, source="git", repo_path="/x", base_branch="main"))
        db.flush()
        db.add(AgentSession(id=ID, project_id=ID, status="running", worktree_path=str(TREE), branch="x", base_commit="x"))
    services = clean_services([{"image": "redis:7-alpine"}])
    spec = SandboxSpec(session_id=ID, image=get_mpm_settings().sandbox_image, network="packages", network_hosts=["example.com"], worktree=str(TREE), services=services)
    box = DockerSandbox(spec)
    failed = []
    try:
        for what, command, ok, expected in CHECKS:
            result = await box.exec(command, cwd=TREE, timeout=120)
            good = (result.exit_code == 0) is ok and expected in result.output and "REACHED" not in result.output
            if what == "no network card":
                good = good and "eth" not in result.output
            print("ok  " if good else "FAIL", what)
            if not good:
                failed.append(what)
                print(f"  exit code {result.exit_code}\n{result.output[-1500:]}")
    finally:
        await box.stop()
        with session_scope() as db:
            db.delete(db.get(AgentSession, ID))
            db.flush()
            db.delete(db.get(Project, ID))
    assert not failed, failed
    print("restricted network: ok")


asyncio.run(main())
