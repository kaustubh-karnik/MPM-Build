"""Sandbox lifecycle: the project's setup command runs in every new container (also one recreated
after the old one was deleted), and the janitor stops idle sandboxes and removes orphaned ones."""

from __future__ import annotations

import asyncio
import json
from datetime import timedelta
from pathlib import Path

import httpx
import pytest

from app.agent import janitor, loop, store
from app.agent import sandbox as sb
from app.agent.sandbox import ExecResult


@pytest.fixture(autouse=True)
def _no_docker_override():
    yield
    sb.set_docker_transport_override(None)


# ---------------------------------------------------------------- on_created


def _create_only_docker(seen: list[str]):
    def handle(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        seen.append(f"{request.method} {path}")
        if path.endswith("/json"):
            return httpx.Response(404, json={"message": "no such container"})
        if path == "/containers/create":
            return httpx.Response(201, json={"Id": "fresh"})
        if path == "/containers/fresh/start":
            return httpx.Response(204)
        return httpx.Response(500, json={"message": f"unexpected {path}"})

    return handle


def test_on_created_runs_only_when_a_container_is_created():
    seen: list[str] = []
    sb.set_docker_transport_override(httpx.MockTransport(_create_only_docker(seen)))
    created: list[str] = []

    async def on_created(container_id: str) -> None:
        created.append(container_id)

    box = sb.DockerSandbox(sb.SandboxSpec(session_id="sessabc", image="mpm-sandbox:latest"), container_id="gone")
    box.on_created = on_created
    assert asyncio.run(box.ensure_started()) == "fresh"
    assert created == ["fresh"]

    def existing(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/containers/fresh/json":
            return httpx.Response(200, json={"Id": "fresh", "State": {"Running": False},
                                             "Config": {"Labels": {"mpm.layout": sb.SANDBOX_LAYOUT,
                                                                   "mpm.env": box.spec.fingerprint()}}})  # fmt: skip
        if request.url.path == "/containers/fresh/start":
            return httpx.Response(204)
        return httpx.Response(500)

    sb.set_docker_transport_override(httpx.MockTransport(existing))
    assert asyncio.run(box.ensure_started()) == "fresh"  # a stopped container is started, not set up again
    assert created == ["fresh"]


# ---------------------------------------------------------------- setup per container


class FakeDockerSandbox(sb.DockerSandbox):
    """ensure_started hands out `ids` in turn: a new id means the container was (re)created."""

    def __init__(self, container_id: str | None, ids: list[str], created: set[str]):
        super().__init__(sb.SandboxSpec(session_id="s1", image="i"), container_id)
        self.ids, self.created, self.commands = ids, created, []

    async def ensure_started(self) -> str:
        self.container_id = self.ids[0]
        if self.container_id in self.created:
            self.created.discard(self.container_id)
            if self.on_created is not None:
                await self.on_created(self.container_id)
        return self.container_id

    async def exec(self, command, **kwargs):
        await self.ensure_started()
        self.commands.append((self.container_id, command))
        return ExecResult(output="ok\n", exit_code=0, duration_ms=1)


class Sink:
    def __init__(self):
        self.events: list[tuple[str, dict]] = []

    async def emit(self, kind: str, data: dict) -> None:
        self.events.append((kind, data))


def _agent(monkeypatch, box: FakeDockerSandbox, context: dict, sandbox_id: str | None):
    info = store.SessionInfo(
        id="s1", project_id="p1", project_name="p", repo_path=Path("."), base_branch="main", worktree=Path("."),
        branch="b", base_commit="c", mode="auto", model_ref=None, project_settings={"setup_command": "npm ci"},
        project_profile={}, context=context, sandbox_id=sandbox_id, budget_usd=None, cost_usd=0.0,
    )  # fmt: skip
    updates: list[dict] = []
    monkeypatch.setattr(store, "update_session", lambda _id, **values: updates.append(values))

    async def sandbox_for(*args, **kwargs):
        return box

    monkeypatch.setattr(loop, "sandbox_for", sandbox_for)
    agent = loop.Agent(info, Sink())

    async def not_cancelled() -> bool:
        return False

    agent.cancelled = not_cancelled
    return agent


def test_setup_runs_in_a_new_container_and_again_after_it_is_recreated(monkeypatch):
    box = FakeDockerSandbox(None, ["c1"], {"c1"})
    agent = _agent(monkeypatch, box, {}, None)
    asyncio.run(agent._ensure_sandbox())
    assert box.commands == [("c1", "npm ci")]
    assert agent.info.context["setup_container"] == "c1"

    # Next run, same container: nothing to do.
    asyncio.run(agent._ensure_sandbox())
    assert box.commands == [("c1", "npm ci")]

    # The container was deleted; the next run gets a new one and sets it up again.
    box.ids, box.created = ["c2"], {"c2"}
    asyncio.run(agent._ensure_sandbox())
    assert box.commands == [("c1", "npm ci"), ("c2", "npm ci")]
    assert agent.info.context["setup_container"] == "c2"
    setup_calls = [d["callId"] for kind, d in agent.sink.events if kind == "tool.start" and d["name"] == "setup"]
    assert setup_calls == ["setup-c1", "setup-c2"]  # distinct ids, so the UI shows both


def test_container_recreated_in_the_middle_of_a_run_is_set_up_before_the_command(monkeypatch):
    box = FakeDockerSandbox("c1", ["c1"], set())
    agent = _agent(monkeypatch, box, {"setup_done": True, "setup_container": "c1"}, "c1")
    asyncio.run(agent._ensure_sandbox())
    box.ids, box.created = ["c2"], {"c2"}  # deleted while the agent was working
    asyncio.run(box.exec("pytest -q", cwd=Path(".")))
    assert box.commands == [("c2", "npm ci"), ("c2", "pytest -q")]


def test_sessions_set_up_before_this_change_are_not_set_up_twice(monkeypatch):
    box = FakeDockerSandbox("c1", ["c1"], set())
    agent = _agent(monkeypatch, box, {"setup_done": True}, "c1")
    asyncio.run(agent._ensure_sandbox())
    assert box.commands == []
    assert agent.info.context["setup_container"] == "c1"


# ---------------------------------------------------------------- janitor


def _make_sessions(specs: dict[str, tuple[str, int]]):
    """specs: session id -> (status, minutes since last update)."""
    from app.db.models import AgentSession, Project, utcnow
    from app.db.session import run_migrations, session_scope

    run_migrations()
    with session_scope() as db:
        db.add(Project(id="p1", name="p", source="local", repo_path="/r", base_branch="main"))
        for sid, (status, minutes) in specs.items():
            when = utcnow() - timedelta(minutes=minutes)
            db.add(AgentSession(id=sid, project_id="p1", status=status, worktree_path="/w", branch="b",
                                base_commit="c", created_at=when, updated_at=when))  # fmt: skip


def _janitor_docker(containers: list[tuple[str, str, str]], calls: list[str]):
    """containers: (container id, session id, state)."""

    def handle(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/containers/json":
            assert json.loads(request.url.params["filters"]) == {"label": ["mpm.session"]}
            return httpx.Response(200, json=[{"Id": cid, "State": state, "Labels": {"mpm.session": sid, "mpm.role": "sandbox"}}
                                             for cid, sid, state in containers])  # fmt: skip
        calls.append(f"{request.method} {path}")
        if path.endswith("/stop"):
            return httpx.Response(204)
        if request.method == "DELETE":
            return httpx.Response(204)
        return httpx.Response(500)

    return handle


def test_janitor_stops_idle_sandboxes_and_removes_orphans(mpm_env, monkeypatch):
    from app.core.settings import reset_mpm_settings_cache

    monkeypatch.setenv("MPM_SANDBOX_DRIVER", "docker")
    reset_mpm_settings_cache()
    _make_sessions({
        "idle": ("idle", 45), "recent": ("idle", 5), "running": ("running", 300),
        "waiting": ("awaiting_approval", 90), "stopped": ("idle", 300),
    })  # fmt: skip
    calls: list[str] = []
    sb.set_docker_transport_override(httpx.MockTransport(_janitor_docker([
        ("c-idle", "idle", "running"), ("c-recent", "recent", "running"), ("c-running", "running", "running"),
        ("c-waiting", "waiting", "running"), ("c-stopped", "stopped", "exited"), ("c-orphan", "deleted", "running"),
    ], calls)))  # fmt: skip

    result = asyncio.run(janitor.sweep_sandboxes())
    assert sorted(result.stopped) == ["c-idle", "c-waiting"]
    assert result.removed == ["c-orphan"]
    assert "DELETE /containers/c-orphan" in calls
    assert not any("c-running" in c or "c-recent" in c or "c-stopped" in c for c in calls)


def test_janitor_never_stops_when_idle_minutes_is_zero(mpm_env, monkeypatch):
    from app.core.settings import reset_mpm_settings_cache

    monkeypatch.setenv("MPM_SANDBOX_DRIVER", "docker")
    monkeypatch.setenv("MPM_SANDBOX_IDLE_MINUTES", "0")
    reset_mpm_settings_cache()
    _make_sessions({"idle": ("idle", 600)})
    calls: list[str] = []
    sb.set_docker_transport_override(httpx.MockTransport(_janitor_docker([("c-idle", "idle", "running")], calls)))
    assert asyncio.run(janitor.sweep_sandboxes()).stopped == []
    assert calls == []


def test_janitor_does_nothing_with_the_local_driver(mpm_env, monkeypatch):
    from app.core.settings import reset_mpm_settings_cache

    monkeypatch.setenv("MPM_SANDBOX_DRIVER", "local")
    reset_mpm_settings_cache()
    result = asyncio.run(janitor.sweep_sandboxes())
    assert result.stopped == [] and result.removed == []
