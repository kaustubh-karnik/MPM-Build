from __future__ import annotations

import shutil
import socket
import subprocess
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.llm.adapters.base import set_transport_override
from tests.llm_fakes import FakeProvider

FIXTURES_DIR = Path(__file__).parent / "fixtures"


@pytest.fixture(autouse=True)
def _private_data_dir(tmp_path, monkeypatch):
    """Every test gets its own data dir (git worktree links etc. never land in the repo)."""
    from app.core.settings import reset_mpm_settings_cache

    monkeypatch.setenv("MPM_DATA_DIR", str(tmp_path / "mpm-data"))
    # Scripted models answer a fixed sequence; tests that want post-session reflection turn it on.
    monkeypatch.setenv("MPM_MEMORY_REFLECTION", "false")
    monkeypatch.setenv("MPM_TASK_REVIEW", "false")  # likewise
    # The developer's own .env must not change what the tests see.
    for name in ("MPM_SETUP_TOKEN", "MPM_PUBLIC_URL", "MPM_DOMAIN", "MPM_WEB_BIND", "MPM_API_BIND"):
        monkeypatch.setenv(name, "")
    reset_mpm_settings_cache()
    yield
    reset_mpm_settings_cache()


@pytest.fixture()
def mpm_env(tmp_path, monkeypatch):
    """Isolated data dir + SQLite database per test; no Redis."""
    from app.core.secrets import reset_secrets_cache
    from app.core.settings import reset_mpm_settings_cache
    from app.db.session import reset_db_cache

    data_dir = tmp_path / "mpm-data"
    monkeypatch.setenv("MPM_DATA_DIR", str(data_dir))
    monkeypatch.setenv("MPM_DATABASE_URL", f"sqlite:///{(tmp_path / 'test.db').as_posix()}")
    monkeypatch.delenv("MPM_REDIS_URL", raising=False)
    monkeypatch.delenv("MPM_MASTER_KEY", raising=False)
    monkeypatch.setenv("MPM_AUTO_MIGRATE", "true")

    reset_mpm_settings_cache()
    reset_db_cache()
    reset_secrets_cache()
    yield data_dir
    reset_db_cache()
    reset_mpm_settings_cache()
    reset_secrets_cache()


@pytest.fixture()
def client(mpm_env):
    from app.auth.limits import login_limiter
    from app.main import create_app

    login_limiter.memory.clear()
    with TestClient(create_app()) as test_client:
        yield test_client


ADMIN = {"email": "admin@example.com", "password": "correct-horse-battery", "displayName": "Admin"}


@pytest.fixture()
def admin_client(client):
    response = client.post("/api/auth/setup", json=ADMIN)
    assert response.status_code == 201, response.text
    return client


@pytest.fixture()
def fixture_repo(tmp_path):
    """Copy a fixture repo into tmp so caches written by retrieval don't land in the source tree."""

    def _copy(name: str) -> Path:
        destination = tmp_path / "repos" / name
        shutil.copytree(FIXTURES_DIR / name, destination)
        return destination

    return _copy


# ---------------------------------------------------------------- agent runs (scripted fake model)


@pytest.fixture()
def fake(monkeypatch):
    provider = FakeProvider()
    set_transport_override(provider.transport())
    monkeypatch.setattr("app.llm.net.socket.getaddrinfo", lambda host, port: [(socket.AF_INET, 0, 0, "", ("203.0.113.10", 0))])
    monkeypatch.setattr("app.llm.gateway._backoff", lambda attempt: 0)
    yield provider
    set_transport_override(None)


@pytest.fixture()
def agent_client(admin_client, fake, monkeypatch, tmp_path):
    monkeypatch.setenv("MPM_SANDBOX_DRIVER", "local")
    from app.core.settings import reset_mpm_settings_cache

    reset_mpm_settings_cache()
    provider = admin_client.post("/api/llm/providers", json={"preset": "openai", "apiKey": "sk-test-1234567890"}).json()
    model = admin_client.post(f"/api/llm/providers/{provider['id']}/models", json={"modelId": "gpt-test"}).json()
    assert admin_client.put("/api/llm/roles/main", json={"modelIds": [model["id"]]}).status_code == 200
    admin_client.model_id = model["id"]
    return admin_client


@pytest.fixture()
def shop_repo(tmp_path):
    repo = tmp_path / "py_shop"
    shutil.copytree(FIXTURES_DIR / "py_shop", repo, ignore=shutil.ignore_patterns("__pycache__", ".pytest_cache"))
    subprocess.run(["git", "init", "-q", "-b", "main"], cwd=repo, check=True)
    subprocess.run(["git", "add", "-A"], cwd=repo, check=True)
    subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "-m", "init"], cwd=repo, check=True
    )
    return repo
