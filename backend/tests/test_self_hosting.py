"""What protects an MPM that other people can reach: setup code, sign-in limits, lost jobs, no silent loss of isolation."""

from __future__ import annotations

import asyncio
from datetime import timedelta

import pytest
import redis
from pydantic import ValidationError
from starlette.requests import Request

from app.auth import client_address as addresses
from app.auth.limits import MAX_PER_ACCOUNT, MAX_PER_ADDRESS, LoginLimiter, RedisStore
from app.core.settings import MpmSettings, get_mpm_settings, reset_mpm_settings_cache
from tests.conftest import ADMIN


@pytest.fixture()
def configure(monkeypatch):
    def _set(**values: str) -> None:
        for name, value in values.items():
            monkeypatch.setenv(f"MPM_{name.upper()}", value)
        reset_mpm_settings_cache()

    return _set


# ---------------------------------------------------------------- setup code


def test_setup_needs_the_code_when_one_is_set(client, configure):
    configure(setup_token="the-code")
    status = client.get("/api/auth/status").json()
    assert status["setupRequired"] and status["setupTokenRequired"]
    for given in ({}, {"setupToken": "wrong"}, {"setupToken": "the-codé"}):
        assert client.post("/api/auth/setup", json={**ADMIN, **given}).status_code == 403
    assert client.get("/api/auth/status").json()["setupRequired"] is True
    assert client.post("/api/auth/setup", json={**ADMIN, "setupToken": " the-code "}).status_code == 201
    assert client.get("/api/auth/status").json()["setupTokenRequired"] is False


def test_a_public_install_without_a_code_stays_closed(client, configure):
    configure(public_url="https://mpm.example.com")
    response = client.post("/api/auth/setup", json=ADMIN)
    assert response.status_code == 403
    assert "MPM_SETUP_TOKEN" in response.json()["detail"]["message"]


@pytest.mark.parametrize(
    ("name", "value", "public"),
    [
        ("public_url", "", False),
        ("public_url", "http://localhost:3000", False),
        ("public_url", "http://127.0.0.1:3000", False),
        ("public_url", "http://[::1]:3000", False),
        ("public_url", "https://mpm.example.com", True),
        ("public_url", "mpm.example.com", True),
        ("public_url", "https://localhost.example.com", True),
        ("domain", "localhost", False),
        ("domain", "mpm.example.com", True),
        ("web_bind", "127.0.0.1", False),
        ("web_bind", "0.0.0.0", True),
        ("api_bind", "192.168.1.5", True),
    ],
)
def test_which_settings_mean_others_can_reach_it(configure, name, value, public):
    configure(**{name: value})
    assert get_mpm_settings().is_public is public


# ---------------------------------------------------------------- client address


def _address(peer: str, *forwarded: str) -> str:
    headers = [(b"x-forwarded-for", value.encode()) for value in forwarded]
    return addresses.client_address(Request({"type": "http", "headers": headers, "client": (peer, 1)}))


def test_forwarded_addresses_are_only_believed_from_our_proxies(configure, monkeypatch):
    names = {"web": "172.18.0.5", "caddy": "172.18.0.6"}

    def lookup(host, _port):
        if host not in names:
            raise OSError("unknown host")
        return [(0, 0, 0, "", (names[host], 0))]

    monkeypatch.setattr(addresses.socket, "getaddrinfo", lookup)
    monkeypatch.setattr(addresses, "_cache", {})
    configure(trusted_proxies="web, caddy, not-running, 10.0.0.0/8")

    assert _address("198.51.100.7", "203.0.113.1") == "198.51.100.7"  # straight to the API: the header is a claim
    assert _address("172.18.0.5", "203.0.113.1") == "203.0.113.1"
    assert _address("172.18.0.5", "6.6.6.6, 203.0.113.1") == "203.0.113.1"  # what the visitor claimed is ignored
    assert _address("172.18.0.5", "6.6.6.6", "203.0.113.1, ::ffff:172.18.0.6") == "203.0.113.1"  # through caddy and web
    assert _address("172.18.0.5", "203.0.113.1, 10.1.2.3") == "203.0.113.1"
    assert _address("172.18.0.5", "garbage") == "172.18.0.5"
    assert _address("172.18.0.5") == "172.18.0.5"


def test_changing_the_forwarded_header_does_not_reset_the_limit(admin_client):
    codes = [
        admin_client.post(
            "/api/auth/login", json={"email": ADMIN["email"], "password": "wrong-password"}, headers={"X-Forwarded-For": f"203.0.113.{i}"}
        ).status_code
        for i in range(MAX_PER_ADDRESS + 1)
    ]
    assert codes == [401] * MAX_PER_ADDRESS + [429]


# ---------------------------------------------------------------- limits


class FakeRedis:
    """The few commands RedisStore uses, without expiry."""

    def __init__(self):
        self.data: dict[str, int] = {}
        self.results: list = []

    def pipeline(self, transaction=True):
        self.results = []
        return self

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        return None

    def execute(self):
        return self.results

    def set(self, key, value, ex=None, nx=False):
        assert ex, "every key must expire"
        if not (nx and key in self.data):
            self.data[key] = value
        self.results.append(True)

    def incr(self, key):
        self.data[key] += 1
        self.results.append(self.data[key])

    def exists(self, key):
        return int(key in self.data)

    def delete(self, key):
        self.data.pop(key, None)


@pytest.fixture(params=["memory", "redis"])
def limiter(request, configure, monkeypatch):
    made = LoginLimiter()
    if request.param == "redis":
        server = FakeRedis()
        monkeypatch.setattr(redis.Redis, "from_url", lambda *a, **k: server)
        configure(redis_url="redis://test")
    else:
        monkeypatch.delenv("MPM_REDIS_URL", raising=False)
        configure(redis_url="")
    return made


def test_many_addresses_share_the_accounts_limit_but_cannot_lock_the_owner_out(limiter):
    limiter.succeeded("owner", "a@example.com")
    allowed = [limiter.attempt(f"attacker-{i}", "a@example.com") for i in range(MAX_PER_ACCOUNT + 5)]
    assert allowed == [True] * MAX_PER_ACCOUNT + [False] * 5
    assert limiter.attempt("owner", "a@example.com")
    assert limiter.attempt("attacker-0", "b@example.com")  # other accounts are unaffected


def test_a_blocked_address_does_not_use_up_the_accounts_limit(limiter):
    for _ in range(MAX_PER_ACCOUNT * 2):
        limiter.attempt("attacker", "a@example.com")
    assert limiter.attempt("someone-else", "a@example.com")


def test_signing_in_clears_the_address_count(limiter):
    for _ in range(MAX_PER_ADDRESS):
        assert limiter.attempt("x", "a@example.com")
    limiter.succeeded("x", "a@example.com")
    assert limiter.attempt("x", "a@example.com")


def test_limits_still_work_when_redis_is_down(configure, monkeypatch):
    def down(*_args, **_kwargs):
        raise redis.ConnectionError("down")

    configure(redis_url="redis://test")
    monkeypatch.setattr(RedisStore, "count", down)
    limiter = LoginLimiter()
    assert [limiter.attempt("x", "a@example.com") for _ in range(MAX_PER_ADDRESS + 1)] == [True] * MAX_PER_ADDRESS + [False]


# ---------------------------------------------------------------- queue


class FakePool:
    def __init__(self):
        self.jobs: dict[str, str] = {}

    async def enqueue_job(self, _name, session_id, _job_id):
        if _job_id in self.jobs:
            return None
        self.jobs[_job_id] = session_id
        return object()


def _set(session_id: str, **values) -> None:
    from sqlalchemy import update

    from app.db.models import AgentSession
    from app.db.session import session_scope

    with session_scope() as db:
        db.execute(update(AgentSession).where(AgentSession.id == session_id).values(**values))


@pytest.fixture()
def session_id(agent_client, shop_repo):
    from app.agent.sessions import create_session
    from app.db.models import Project
    from app.db.session import session_scope

    created = agent_client.post("/api/projects", json={"source": "local", "path": str(shop_repo)})
    assert created.status_code == 201, created.text
    with session_scope() as db:
        session = create_session(db, db.get(Project, created.json()["id"]), title="t", mode="auto", model_ref=None)
        db.flush()
        return session.id


def test_only_a_queued_session_can_be_claimed_and_only_once(session_id):
    from app.agent import store

    for status in ("idle", "cancelled", "interrupted", "error", "running"):
        _set(session_id, status=status)
        assert store.claim(session_id) is False, status
    _set(session_id, status="queued")
    assert [store.claim(session_id), store.claim(session_id)] == [True, False]


def test_a_session_whose_job_was_lost_is_queued_again_once(session_id, monkeypatch):
    from app.agent import runner
    from app.db.models import utcnow

    pool = FakePool()

    async def get_pool():
        return pool

    monkeypatch.setattr(runner, "_arq_pool", get_pool)
    _set(session_id, status="queued", updated_at=utcnow())
    assert asyncio.run(runner.requeue_stranded()) == 0  # just queued: its job is on its way
    _set(session_id, status="queued", updated_at=utcnow() - timedelta(minutes=5))
    assert asyncio.run(runner.requeue_stranded()) == 1
    assert asyncio.run(runner.requeue_stranded()) == 0
    assert list(pool.jobs.values()) == [session_id]
    pool.jobs.clear()
    _set(session_id, status="running", updated_at=utcnow() - timedelta(minutes=5))
    assert asyncio.run(runner.requeue_stranded()) == 0


def test_a_task_left_waiting_by_a_killed_worker_is_started(session_id, monkeypatch):
    from app.agent import runner
    from app.db.models import AgentSession, TaskQueueItem
    from app.db.session import session_scope

    started: list[str] = []

    async def dispatch(new_session: str) -> None:
        started.append(new_session)

    monkeypatch.setattr(runner, "dispatch", dispatch)
    with session_scope() as db:
        project_id = db.get(AgentSession, session_id).project_id
        db.add(TaskQueueItem(project_id=project_id, title="a", prompt="a", source={"kind": "manual"}, status="queued"))
    asyncio.run(runner.requeue_stranded())
    asyncio.run(runner.requeue_stranded())
    assert len(started) == 1


# ---------------------------------------------------------------- isolation


@pytest.mark.parametrize("docker_reachable", [True, False])
def test_a_public_install_never_falls_back_to_no_sandbox(configure, monkeypatch, docker_reachable):
    from app.agent import sandbox

    async def available():
        return docker_reachable

    monkeypatch.setattr(sandbox, "docker_available", available)
    configure(sandbox_driver="auto", public_url="https://mpm.example.com")
    assert asyncio.run(sandbox.resolve_driver()) == "docker"
    configure(sandbox_driver="local")
    with pytest.raises(sandbox.SandboxEnvironmentError, match="MPM_ALLOW_UNSANDBOXED"):
        asyncio.run(sandbox.resolve_driver())
    configure(allow_unsandboxed="true")
    assert asyncio.run(sandbox.resolve_driver()) == "local"


def test_the_ui_says_why_commands_are_refused(admin_client, configure):
    configure(sandbox_driver="local", domain="mpm.example.com")
    body = admin_client.get("/api/agent/environment").json()
    assert body["isolated"] is False and "Refusing to run" in body["problem"]


# ---------------------------------------------------------------- concurrency


def test_concurrent_runs_setting(configure):
    assert MpmSettings(_env_file=None).max_concurrent_runs == 8
    configure(max_concurrent_runs="2")
    assert get_mpm_settings().max_concurrent_runs == 2
    with pytest.raises(ValidationError):
        MpmSettings(max_concurrent_runs=0)
